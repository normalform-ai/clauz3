"""Remote control: an on-demand LAN listener so a phone can approve.

Modelled on tatr's remote control. The service always listens on loopback.
:class:`RemoteControl` adds a second listener on the machine's current private
LAN address at the same port, on the same event loop, and removes it again
without touching the loopback listener.

Each start mints a fresh *remote credential*, separate from the local approver
key, so stopping signs out only remote browsers. The share URL carries it in
the fragment (``#key=…``), which browsers never send to the server, so it never
reaches a request line or a log. The page posts it once to
``/ui/remote/session`` in exchange for an HttpOnly session cookie and strips it
from the address bar.

Every request on the LAN listener goes through :class:`RemoteGate`, which
denies by default: without a valid remote session only the sign-in page, its
static assets, ``/health`` and the exchange itself are reachable. The gate also
pins the ``Host`` header, drops ``Authorization`` headers (only the remote
session cookie authenticates there), and refuses the local sign-in link, run
submissions and the remote-control lifecycle, which stay loopback-only.

Remote control can instead go through Tailscale (``start("tailscale")``): the
remote listener then binds an ephemeral loopback port, and one ``tailscale
serve`` entry proxies HTTPS on the workspace's port number to it (see
:mod:`clauz3.approvals.tailscale`). The same gate, credential and sessions
apply; the phone's address comes from tailscaled's ``X-Forwarded-For``.

>>> http_origin("fd00::5", 8765) + "/#key=abc"
'http://[fd00::5]:8765/#key=abc'
"""

import asyncio
import base64
import copy
import io
import ipaddress
import logging
import re
import secrets
import socket
import sys
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import ifaddr
import segno
import uvicorn
from starlette.requests import cookie_parser

from clauz3.approvals.login_links import APPROVER_SESSION_COOKIE, http_origin
from clauz3.approvals.tailscale import (
    SERVE_TIMEOUT,
    STATUS_TIMEOUT,
    Tailscale,
    TailscaleStatus,
    commands,
)

logger = logging.getLogger(__name__)

#: Scope key :class:`RemoteGate` sets on every request it lets through: the
#: LAN host the request was addressed to. Its absence means loopback.
REMOTE_SCOPE = "clauz3.remote_host"

#: Scope key alongside :data:`REMOTE_SCOPE`: the origin the phone uses,
#: ``http://<lan>:<port>`` or ``https://<name>.ts.net[:<port>]``.
REMOTE_ORIGIN_SCOPE = "clauz3.remote_origin"

#: Seconds a ``tailscale status`` result answers availability for.
STATUS_TTL = 5.0

#: Path that exchanges the remote credential for a session cookie.
SESSION_PATH = "/ui/remote/session"

#: Failed exchanges allowed per client address within ``FAILURE_WINDOW``.
MAX_FAILURES = 5
FAILURE_WINDOW = 60.0

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class RemoteControlError(RuntimeError):
    """Remote control could not start or stop."""


class TooManyAttempts(Exception):
    """A client failed the credential exchange too often; wait and retry."""


def _refusal(value: str) -> str | None:
    """Why ``value`` is no private LAN address, or ``None`` if it is one."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "not a numeric address"
    return (
        "loopback"
        if address.is_loopback
        else "a wildcard address"
        if address.is_unspecified
        else "link-local"
        if address.is_link_local
        else "multicast"
        if address.is_multicast
        else "not a private address"
        if not address.is_private
        else None
    )


def usable_lan_address(value: str) -> str:
    """``value`` if it is a concrete private LAN address, else raise.

    >>> usable_lan_address("192.168.1.23")
    '192.168.1.23'
    >>> usable_lan_address("10.0.0.7")
    '10.0.0.7'
    >>> for bad in ["127.0.0.1", "0.0.0.0", "::", "169.254.1.1", "224.0.0.1",
    ...             "8.8.8.8", "100.100.1.1", "::1", "fe80::1", "my-laptop.local"]:
    ...     try:
    ...         usable_lan_address(bad)
    ...     except RemoteControlError as exc:
    ...         print(exc)
    remote control refuses 127.0.0.1: loopback
    remote control refuses 0.0.0.0: a wildcard address
    remote control refuses ::: a wildcard address
    remote control refuses 169.254.1.1: link-local
    remote control refuses 224.0.0.1: multicast
    remote control refuses 8.8.8.8: not a private address
    remote control refuses 100.100.1.1: not a private address
    remote control refuses ::1: loopback
    remote control refuses fe80::1: link-local
    remote control refuses my-laptop.local: not a numeric address
    """
    reason = _refusal(value)
    if reason is not None:
        raise RemoteControlError(f"remote control refuses {value}: {reason}")
    return value


#: Interfaces a phone on the same Wi-Fi cannot reach: VM and container
#: bridges (macOS bridge100, VMware vmnet, docker0), and tunnels (VPNs,
#: Tailscale's own utun), whose private addresses belong to another network.
VIRTUAL_PREFIXES = (
    "bridge", "vmnet", "vboxnet", "docker", "br-", "virbr", "veth", "vnic",
    "podman", "cni", "lxcbr", "lxdbr", "utun", "tun", "tap", "wg", "ipsec",
    "tailscale", "zt",
)  # fmt: skip


def is_virtual_interface(name: str) -> bool:
    """Whether ``name`` is a VM bridge or tunnel rather than a real network.

    >>> [is_virtual_interface(n) for n in ["en0", "wlan0", "eth0", "bridge100",
    ...                                     "vmnet8", "docker0", "utun4"]]
    [False, False, False, True, True, True, True]
    """
    return name.lower().startswith(VIRTUAL_PREFIXES)


#: The only addresses Tailscale assigns to tailnet devices.
TAILNET_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)


def is_tailnet_address(value: str) -> bool:
    """Whether ``value`` is an address Tailscale gives a device.

    >>> [is_tailnet_address(v) for v in ["100.101.1.2", "fd7a:115c:a1e0::5",
    ...                                   "8.8.8.8", "127.0.0.1", "phone"]]
    [True, True, False, False, False]
    """
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return any(address in network for network in TAILNET_NETWORKS)


#: Interface names of Wi-Fi, Ethernet and USB tethering: macOS en0, Linux
#: eth0, enp3s0, eno1, ens33, wlan0, wlp2s0, usb0, rndis0, enx<MAC>.
PHYSICAL_PATTERN = re.compile(
    r"(en|eth|wlan|usb|rndis)\d+|en[osp]\w+|enx[0-9a-f]+|wl[a-z0-9]+"
)


def is_physical_interface(name: str) -> bool:
    """Whether ``name`` looks like Wi-Fi or Ethernet, for the fallback.

    >>> [is_physical_interface(n) for n in ["en0", "en1", "eth0", "enp3s0",
    ...                                      "wlp2s0", "usb0", "enx00e04c680001",
    ...                                      "gpd0", "cscotun0", "ppp0"]]
    [True, True, True, True, True, True, True, False, False, False]
    """
    return PHYSICAL_PATTERN.fullmatch(name) is not None


@dataclass(frozen=True)
class Interface:
    """One address of one network interface."""

    name: str
    address: str


@dataclass(frozen=True)
class LanChoice:
    """The address remote control would listen on, or why there is none."""

    address: str | None
    reason: str | None = None
    interface: str | None = None


#: How the reasons name this computer.
MACHINE = "This Mac" if sys.platform == "darwin" else "This computer"


def choose_lan_address(
    default: str | None, interfaces: Sequence[Interface], machine: str = MACHINE
) -> LanChoice:
    """The private LAN address to listen on, by the same rules as Start.

    ``default`` is the address of the interface holding the default route.
    It wins when usable; otherwise any other private address on a real
    interface does (a Mac on public Ethernet that also joined a phone's
    hotspot). VM bridges and tunnels never count.

    >>> lbl = [Interface("en0", "198.128.28.29"),
    ...        Interface("bridge100", "192.168.64.1"),
    ...        Interface("utun8", "fd7a:115c:a1e0::1")]
    >>> print(choose_lan_address("198.128.28.29", lbl, "This Mac").reason)
    ... # doctest: +NORMALIZE_WHITESPACE
    This Mac's network address is public (198.128.28.29),
    so remote control can't listen safely here.
    >>> print(choose_lan_address(None, lbl[1:], "This Mac").reason)
    ... # doctest: +NORMALIZE_WHITESPACE
    This Mac's only private address (192.168.64.1) belongs to a virtual
    network (bridge100), which a phone on your Wi-Fi usually can't
    reach.
    >>> hotspot = [*lbl, Interface("en1", "172.20.10.2")]
    >>> choose_lan_address("198.128.28.29", hotspot)
    LanChoice(address='172.20.10.2', reason=None, interface='en1')
    >>> choose_lan_address("192.168.1.23", [Interface("en0", "192.168.1.23")])
    LanChoice(address='192.168.1.23', reason=None, interface='en0')
    >>> print(choose_lan_address(None, [], "This Mac").reason)
    This Mac isn't connected to a network.
    >>> print(choose_lan_address("100.80.1.2", [], "This Mac").reason)
    ... # doctest: +NORMALIZE_WHITESPACE
    This Mac's network address (100.80.1.2) is a shared carrier or VPN
    address, not a private one, so remote control can't listen safely here.
    """
    names = {item.address: item.name for item in interfaces}

    def usable(address: str) -> bool:
        # A tailnet ULA is "private" too, whatever its interface is called.
        return (
            _refusal(address) is None
            and not is_tailnet_address(address)
            and not is_virtual_interface(names.get(address, ""))
        )

    if default is not None and usable(default):
        return LanChoice(default, interface=names.get(default))
    # Beyond the default route, only interfaces named like Wi-Fi or Ethernet:
    # a VPN adapter with an unfamiliar name must not get the listener.
    # IPv4 first: a phone types or scans it more reliably than a bracketed ULA.
    for item in sorted(interfaces, key=lambda i: ":" in i.address):
        if usable(item.address) and is_physical_interface(item.name):
            return LanChoice(item.address, interface=item.name)
    bridged = next(
        (
            item
            for item in sorted(interfaces, key=lambda i: ":" in i.address)
            if _refusal(item.address) is None
        ),
        None,
    )
    refusal = _refusal(default) if default is not None else None
    if refusal == "not a private address":
        assert default is not None
        if ipaddress.ip_address(default) in ipaddress.ip_network("100.64.0.0/10"):
            return LanChoice(
                None,
                f"{machine}'s network address ({default}) is a shared carrier or "
                "VPN address, not a private one, so remote control can't listen "
                "safely here.",
            )
        return LanChoice(
            None,
            f"{machine}'s network address is public ({default}), so remote "
            "control can't listen safely here.",
        )
    if default is not None and refusal is None:
        bridged = Interface(names.get(default, "unknown interface"), default)
    if bridged is not None:
        return LanChoice(
            None,
            f"{machine}'s only private address ({bridged.address}) belongs to a "
            f"virtual network ({bridged.name}), which a phone on your Wi-Fi "
            "usually can't reach.",
        )
    if default is not None:
        return LanChoice(
            None, f"{machine} has no usable network address ({default} is {refusal})."
        )
    return LanChoice(None, f"{machine} isn't connected to a network.")


def default_route_address() -> str | None:
    """The address of the interface that holds the default route, if any.

    Connecting a UDP socket picks the outgoing interface without sending
    anything; 192.0.2.1 is a documentation address.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:  # ENETUNREACH: no default route
            return None
        address: str = probe.getsockname()[0]
        return address


def list_interfaces() -> list[Interface]:
    """Every address of every interface, in the system's order."""
    return [
        Interface(adapter.name, ip.ip if isinstance(ip.ip, str) else ip.ip[0])
        for adapter in ifaddr.get_adapters()
        for ip in adapter.ips
    ]


def bind_listener(host: str, port: int) -> socket.socket:
    """A listening TCP socket on ``host:port``, not inherited by children."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    listener.set_inheritable(False)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((host, port))
    except OSError as exc:
        listener.close()
        raise RemoteControlError(f"could not listen on {host}:{port}: {exc}") from None
    listener.listen(128)
    listener.setblocking(False)
    return listener


def is_same_host(client: str, lan_host: str) -> bool:
    """Whether ``client`` is an address of this computer, on any interface.

    Ownership, not equality with one address: a program here could connect
    from docker0, a VPN tunnel or a second network card. An address this
    host can bind is its own. Anything that is not an IP address is refused
    as if it were local.

    >>> is_same_host("127.0.0.1", "192.168.1.23"), is_same_host("::1", "10.0.0.2")
    (True, True)
    >>> is_same_host("192.0.2.77", "192.168.1.23")  # a documentation address
    False
    >>> is_same_host("not-an-address", "192.168.1.23")
    True
    """
    if client == lan_host:
        return True
    try:
        address = ipaddress.ip_address(client)
    except ValueError:
        return True
    if address.is_loopback:
        return True
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        try:
            probe.bind((client, 0))
        except OSError:  # EADDRNOTAVAIL: some other machine's address
            return False
    return True


def new_credential() -> str:
    """A fresh remote credential: 256 random bits, URL-safe."""
    return secrets.token_urlsafe(32)


def qr_data_uri(url: str) -> str:
    """An SVG QR code for ``url`` as a ``data:`` URI for an ``<img>``."""
    output = io.BytesIO()
    segno.make_qr(url, error="M", boost_error=False).save(
        output, kind="svg", scale=4, border=4, xmldecl=False, svgns=True
    )
    return "data:image/svg+xml;base64," + base64.b64encode(output.getvalue()).decode()


@dataclass(frozen=True)
class Route:
    """How a phone reaches a running remote control.

    ``lan``: a listener on the private LAN address, plain HTTP. ``tailscale``:
    a loopback listener that ``tailscale serve`` proxies HTTPS to; every
    connection then comes from tailscaled on loopback, which names the phone
    in ``X-Forwarded-For``.

    >>> route = Route("tailscale", "mac.ts.net", "https://mac.ts.net:8765")
    >>> route.authority, route.behind_proxy
    ('mac.ts.net:8765', True)
    """

    via: str
    #: The hostname the phone uses (what :data:`REMOTE_SCOPE` carries).
    host: str
    #: The origin the phone opens, without a trailing slash.
    origin: str
    #: The LAN interface listened on, when known.
    interface: str | None = None

    @property
    def authority(self) -> str:
        return self.origin.partition("://")[2]

    @property
    def behind_proxy(self) -> bool:
        return self.via == "tailscale"


@dataclass
class _Active:
    """One running generation of remote control."""

    generation: int
    route: Route
    key: str
    server: asyncio.base_events.Server
    #: Remote session -> the client address that redeemed it.
    sessions: dict[str, str] = field(default_factory=dict)
    transports: "weakref.WeakSet[asyncio.BaseTransport]" = field(
        default_factory=weakref.WeakSet
    )


class RemoteControl:
    """The remote listener's lifecycle, credential and remote sessions.

    :meth:`attach` hands it the running uvicorn server; :meth:`start` and
    :meth:`stop` then run on that server's event loop (from async endpoints),
    so the remote listener shares the loop, the app and its live
    conversations.
    """

    def __init__(
        self,
        port: int,
        *,
        host_resolver: Callable[[], str | None] = default_route_address,
        interfaces: Callable[[], Sequence[Interface]] = list_interfaces,
        tailscale: Tailscale | None = None,
        binder: Callable[[str, int], socket.socket] = bind_listener,
        credential_factory: Callable[[], str] = new_credential,
        clock: Callable[[], float] = time.monotonic,
        same_host: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.port = port
        self.same_host = same_host or is_same_host
        self.tailscale = tailscale or Tailscale()
        self._host_resolver = host_resolver
        self._interfaces = interfaces
        self._binder = binder
        self._credential_factory = credential_factory
        self._clock = clock
        self._server: Any = None
        self._active: _Active | None = None
        self._generation = 0
        self._error: str | None = None
        self._lock = asyncio.Lock()
        # Sync endpoints check sessions from the thread pool.
        self._sessions_lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        #: Whether a ``tailscale serve`` entry of ours exists to remove.
        self._served = False
        self._status_cache: tuple[float, TailscaleStatus] | None = None
        self.failed_attempts = 0
        self.last_failure_from: str | None = None

    def attach(self, server: Any) -> None:
        """Serve remote connections with ``server`` (a ``uvicorn.Server``)."""
        self._server = server

    def lan_choice(self) -> LanChoice:
        """The LAN address Start would use now, or why there is none."""
        return choose_lan_address(self._host_resolver(), self._interfaces())

    def _tailscale_status(self) -> TailscaleStatus:
        """``tailscale status``, reused for :data:`STATUS_TTL` seconds.

        Every workspace tab's badge and the open sheet's poll ask; one
        subprocess every few seconds is enough.
        """
        now = self._clock()
        cached = self._status_cache
        if cached is None or now - cached[0] >= STATUS_TTL:
            cached = self._status_cache = (now, self.tailscale.status())
        return cached[1]

    def availability(self) -> dict[str, object]:
        """Whether each route can start now, for the sheet and its badge.

        Reads the network and ``tailscale status`` (read-only); it changes
        nothing.
        """
        lan = self.lan_choice()
        tailscale = self._tailscale_status()
        return {
            "lan": {"ok": lan.address is not None, "address": lan.address,
                    "interface": lan.interface, "reason": lan.reason},
            "tailscale": {
                "ok": tailscale.ok,
                "installed": tailscale.installed,
                "name": tailscale.name,
                "reason": tailscale.reason,
                "commands": commands(self.port, tailscale.name)
                if tailscale.name
                else [],
            },
        }  # fmt: skip

    def snapshot(self, *, manage: bool, reveal: bool = True) -> dict[str, object]:
        """What the Remote control sheet shows.

        Only a loopback page (``manage``) gets the share URL and its QR, and
        only when it asks to ``reveal`` them (the open sheet): a phone already
        holds the credential and cannot start or stop. A stopped remote
        control also tells a loopback page whether each route could start.
        """
        active = self._active
        url = f"{active.route.origin}/#key={active.key}" if active else None
        return {
            "state": "running" if active else "failed" if self._error else "stopped",
            "error": self._error,
            "manage": manage,
            "via": active.route.via if active else None,
            "origin": active.route.origin if active else None,
            "interface": active.route.interface if active else None,
            "port": self.port,
            "share_url": url if manage and reveal else None,
            "qr": qr_data_uri(url) if manage and reveal and url else None,
            "availability": self.availability() if manage and not active else None,
            "failed_attempts": self.failed_attempts,
            "last_failure_from": self.last_failure_from,
        }

    def _lan_route(self) -> tuple[Route, socket.socket]:
        choice = self.lan_choice()
        if choice.address is None:
            raise RemoteControlError(choice.reason or "no private LAN address")
        host = usable_lan_address(choice.address)
        listener = self._binder(host, self.port)
        route = Route("lan", host, http_origin(host, self.port), choice.interface)
        return route, listener

    async def _tailscale_route(self) -> tuple[Route, socket.socket]:
        status = await asyncio.to_thread(self.tailscale.status)
        if status.name is None:
            raise RemoteControlError(status.reason or "Tailscale is not available")
        # tailscaled is the only intended client of this loopback listener.
        listener = self._binder("127.0.0.1", 0)
        target = f"http://127.0.0.1:{listener.getsockname()[1]}"
        problem = await asyncio.to_thread(self.tailscale.serve, self.port, target)
        if problem is not None:
            listener.close()
            raise RemoteControlError(problem)
        self._served = True
        authority = status.name if self.port == 443 else f"{status.name}:{self.port}"
        return Route("tailscale", status.name, f"https://{authority}"), listener

    async def start(self, via: str = "lan") -> None:
        """Start a remote listener with a fresh credential; a no-op if running.

        ``via`` is ``lan`` (the private LAN address) or ``tailscale`` (an
        HTTPS ``tailscale serve`` entry on the workspace's port number).
        """
        async with self._lock:
            if self._active is not None:
                return
            if self._server is None:
                raise RemoteControlError("remote control is not attached to a server")
            if via not in {"lan", "tailscale"}:
                raise RemoteControlError(f"unknown remote-control route {via!r}")
            # The remote listener reuses uvicorn internals; fail with a clear
            # message, rather than a 500, if a uvicorn release moved them.
            missing = [
                name
                for owner, name in [
                    (self._server.config, "loaded_app"),
                    (self._server.config, "http_protocol_class"),
                    (self._server, "server_state"),
                    (self._server, "lifespan"),
                    (self._server, "servers"),
                ]
                if not hasattr(owner, name)
            ]
            if missing:
                self._error = (
                    "remote control does not support this uvicorn version "
                    f"(missing {', '.join(missing)})"
                )
                raise RemoteControlError(self._error)
            try:
                route, listener = (
                    await self._tailscale_route()
                    if via == "tailscale"
                    else self._lan_route()
                )
            except RemoteControlError as exc:
                self._error = str(exc)
                raise
            try:
                await self._go_live(route, listener)
            except BaseException:
                # Anything between serving and going live: leave nothing behind.
                listener.close()
                await asyncio.to_thread(self._unserve)
                raise
            self._error = None
            self._failures.clear()
            self.failed_attempts = 0
            self.last_failure_from = None

    async def _go_live(self, route: Route, listener: socket.socket) -> None:
        """Serve the gated app on ``listener`` and make it the active route.

        Everything that can fail runs before ``create_server``, so a failure
        leaves only ``listener`` (closed by :meth:`start`) behind.
        """
        key = self._credential_factory()
        self._generation += 1
        generation = self._generation
        transports: weakref.WeakSet[asyncio.BaseTransport] = weakref.WeakSet()
        config = copy.copy(self._server.config)
        config.loaded_app = RemoteGate(
            self._server.config.loaded_app, self, generation, route
        )
        server_state = self._server.server_state
        app_state = self._server.lifespan.state

        def protocol() -> asyncio.Protocol:
            # The same protocol uvicorn builds for the loopback listener,
            # but serving the gated app. An upgraded WebSocket keeps this
            # config, so it is gated too.
            made = config.http_protocol_class(
                config=config, server_state=server_state, app_state=app_state
            )
            # Record the transport, not the protocol: a WebSocket upgrade
            # swaps in a new protocol and drops this one, but keeps the
            # transport, which Stop must close.
            connection_made = made.connection_made

            def record(transport: asyncio.BaseTransport) -> None:
                transports.add(transport)
                connection_made(transport)

            made.connection_made = record
            return made  # type: ignore[no-any-return]

        try:
            server = await asyncio.get_running_loop().create_server(
                protocol, sock=listener, backlog=128
            )
        except OSError as exc:
            self._error = f"could not serve {route.origin}: {exc}"
            raise RemoteControlError(self._error) from None
        # Uvicorn's shutdown closes the servers it lists; without this a
        # reconnecting phone would keep the process from stopping.
        self._server.servers.append(server)
        self._active = _Active(generation, route, key, server, {}, transports)

    def _unserve(self, timeout: float = SERVE_TIMEOUT) -> None:
        """Remove our ``tailscale serve`` entry, if there is one."""
        if self._served and self.tailscale.unserve(self.port, timeout):
            self._served = False

    async def stop(self, *, unserve_timeout: float = SERVE_TIMEOUT) -> None:
        """Revoke the credential and its sessions and close the remote listener.

        Through Tailscale, also remove the ``tailscale serve`` entry; if that
        fails, :meth:`release` tries again.
        """
        async with self._lock:
            active, self._active = self._active, None
            self._error = None
            self._failures.clear()
            self.failed_attempts = 0
            self.last_failure_from = None
            if active is None:
                return
            active.server.close()
            if active.server in self._server.servers:
                self._server.servers.remove(active.server)
            # Abort rather than close: a revoked phone gets nothing more,
            # including queued output, and wait_closed (which on Python 3.12+
            # waits for every accepted connection) returns at once.
            for transport in list(active.transports):
                transport.abort()  # type: ignore[attr-defined]
            await active.server.wait_closed()
            await asyncio.to_thread(self._unserve, unserve_timeout)

    def release(self) -> None:
        """After the server has exited: remove a ``tailscale serve`` entry.

        Uvicorn's shutdown already closed the listener; the serve entry lives
        in tailscaled and would otherwise outlive clauz3.
        """
        self._active = None
        self._unserve()

    def serves(self, generation: int) -> bool:
        return self._active is not None and self._active.generation == generation

    def has_session(self, value: str | None, client: str) -> bool:
        """Whether ``value`` is a live remote session redeemed from ``client``."""
        active = self._active
        if not value or active is None:
            return False
        with self._sessions_lock:
            known = tuple(active.sessions.items())
        return any(
            secrets.compare_digest(value.encode(), session.encode()) and owner == client
            for session, owner in known
        )

    def redeem(self, key: str, client: str) -> str | None:
        """A new remote session for the right credential, else ``None``.

        Failures are counted per client address (for the whole route behind
        ``tailscale serve``, whose addresses come from a header) and logged
        with that address, never with what was sent. Past :data:`MAX_FAILURES` within
        :data:`FAILURE_WINDOW` a client gets :class:`TooManyAttempts`, even
        with the right credential, until the window passes.
        """
        active = self._active
        if active is None:
            return None
        # Behind tailscale serve the client address comes from a header a
        # local program could rotate, so failures count for the whole route.
        throttle = "proxy" if active.route.behind_proxy else client
        now = self._clock()
        recent = [
            t for t in self._failures.pop(throttle, []) if now - t < FAILURE_WINDOW
        ]
        if recent:
            self._failures[throttle] = recent
        if len(recent) >= MAX_FAILURES:
            raise TooManyAttempts
        # surrogatepass: a lone surrogate in the posted JSON is a wrong key,
        # not a 500 that skips the failure count.
        sent = key.encode("utf-8", "surrogatepass")
        if not secrets.compare_digest(sent, active.key.encode()):
            recent.append(now)
            self._failures[throttle] = recent
            self.failed_attempts += 1
            self.last_failure_from = client
            logger.warning(
                "remote control: rejected a sign-in attempt from %s "
                "(%d in the last minute)",
                client,
                len(recent),
            )
            return None
        session = secrets.token_urlsafe(32)
        with self._sessions_lock:
            active.sessions[session] = client
        return session


#: Reachable on the remote listener without a remote session.
_PUBLIC_PATHS = {"/", "/ui", "/health", SESSION_PATH}
_PUBLIC_PREFIXES = ("/ui/assets/", "/ui/approval-assets/")
#: Never reachable on the remote listener.
_LOOPBACK_ONLY = ("/ui/login", "/requests", "/api/asker")
#: Proxy headers the gate consumes, so the app never re-derives the client.
_PROXY_HEADERS = {b"x-forwarded-for", b"x-forwarded-proto", b"x-forwarded-host",
                  b"forwarded"}  # fmt: skip
#: tailscale serve's identity headers: nothing reads them, and a program here
#: could forge them, so they never reach the app either.
_TAILSCALE_HEADER = b"tailscale-"


class RemoteGate:
    """The ASGI app the remote listener serves; see the module docstring."""

    def __init__(
        self, app: ASGIApp, remote: RemoteControl, generation: int, route: Route
    ) -> None:
        self.app = app
        self.remote = remote
        self.generation = generation
        self.route = route

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = [(k.lower(), v) for k, v in scope["headers"]]
        host = next((v.decode("latin-1") for k, v in headers if k == b"host"), "")
        path: str = scope["path"]
        if not self.remote.serves(self.generation):
            await _refuse(scope, receive, send, 403, "remote control is stopped")
            return
        if host.lower() != self.route.authority.lower():
            await _refuse(scope, receive, send, 400, "invalid host header")
            return
        client = scope["client"][0] if scope.get("client") else ""
        if self.route.behind_proxy:
            # tailscaled connects from loopback and appends the phone's
            # tailnet address. A program here could send the same headers,
            # which is why the docs say so and the terminal shows no QR.
            forwarded = b",".join(v for k, v in headers if k == b"x-forwarded-for")
            client = forwarded.decode("latin-1").rpartition(",")[2].strip()
            if not is_tailnet_address(client):
                await _refuse(scope, receive, send, 403, "use the local workspace")
                return
            headers = [
                (k, v)
                for k, v in headers
                if k not in _PROXY_HEADERS and not k.startswith(_TAILSCALE_HEADER)
            ]
            scope = {
                **scope,
                "client": (client, 0),
                "scheme": "https" if scope["type"] == "http" else "wss",
            }
        # Programs on this computer must not pass as a phone: they could read
        # the terminal QR or the copied link, or replay a phone's cookie.
        elif not client or self.remote.same_host(client, self.route.host):
            await _refuse(scope, receive, send, 403, "use the local workspace")
            return
        # Starlette's lenient parser, as the app uses: an odd sibling cookie
        # (another service on this IP) must neither crash nor hide the session.
        session: str | None = None
        for name, value in headers:
            if name == b"cookie":
                found = cookie_parser(value.decode("latin-1"))
                session = found.get(APPROVER_SESSION_COOKIE, session)
        signed_in = self.remote.has_session(session, client)
        public = path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES)
        if (
            any(path == p or path.startswith(p + "/") for p in _LOOPBACK_ONLY)
            or path.startswith("/api/remote/")
            or (path == "/api/requests" and scope.get("method") == "POST")
        ):
            await _refuse(scope, receive, send, 403, "not available remotely")
            return
        if not signed_in and not public:
            await _refuse(scope, receive, send, 401, "remote sign-in required")
            return
        # Only the remote session cookie authenticates here: a bearer header
        # or any other session value is dropped before the app sees it.
        kept = [(k, v) for k, v in headers if k not in {b"authorization", b"cookie"}]
        if signed_in and session is not None:
            kept.append((b"cookie", f"{APPROVER_SESSION_COOKIE}={session}".encode()))
        await self.app(
            {
                **scope,
                "headers": kept,
                REMOTE_SCOPE: self.route.host,
                REMOTE_ORIGIN_SCOPE: self.route.origin,
            },
            receive,
            send,
        )


class RemoteAwareServer(uvicorn.Server):
    """A ``uvicorn.Server`` that stops remote control first on shutdown.

    Stopping as soon as shutdown begins closes the remote listener and
    removes a ``tailscale serve`` entry before uvicorn waits on open
    connections, which a launcher may cut short with SIGKILL.
    """

    def __init__(self, config: uvicorn.Config, remote: RemoteControl) -> None:
        super().__init__(config)
        self.remote = remote
        remote.attach(self)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        try:
            # Briefly: a wedged tailscaled must not eat the launcher's grace
            # period; release() retries once the server has exited.
            await self.remote.stop(unserve_timeout=STATUS_TIMEOUT)
        finally:
            await super().shutdown(sockets)


async def _refuse(
    scope: Scope, receive: Receive, send: Send, status: int, detail: str
) -> None:
    if scope["type"] == "websocket":
        # Accept first so the page sees close code 1008, as it does for a
        # signed-out loopback socket, rather than a failed handshake.
        await receive()
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.close", "code": 1008})
        return
    body = detail.encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
