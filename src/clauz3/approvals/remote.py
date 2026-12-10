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

>>> share_url("192.168.1.23", 8765, "abc")
'http://192.168.1.23:8765/#key=abc'
>>> share_url("fd00::5", 8765, "abc")
'http://[fd00::5]:8765/#key=abc'
"""

import asyncio
import base64
import copy
import io
import ipaddress
import logging
import secrets
import socket
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any

import segno
from starlette.requests import cookie_parser

from clauz3.approvals.login_links import APPROVER_SESSION_COOKIE, http_origin

logger = logging.getLogger(__name__)

#: Scope key :class:`RemoteGate` sets on every request it lets through: the
#: LAN host the request was addressed to. Its absence means loopback.
REMOTE_SCOPE = "clauz3.remote_host"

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


def share_url(host: str, port: int, key: str) -> str:
    """The URL to scan, with the credential in the fragment only."""
    return f"{http_origin(host, port)}/#key={key}"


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
    remote control needs a numeric address, not my-laptop.local
    """
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise RemoteControlError(
            f"remote control needs a numeric address, not {value}"
        ) from None
    reason = (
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
    if reason is not None:
        raise RemoteControlError(f"remote control refuses {value}: {reason}")
    return value


def primary_lan_host() -> str:
    """The private address of the interface that holds the default route.

    Connecting a UDP socket picks the outgoing interface without sending
    anything; 192.0.2.1 is a documentation address.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError as exc:
            raise RemoteControlError(
                f"could not find this computer's network address: {exc}"
            ) from None
        return usable_lan_address(probe.getsockname()[0])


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


@dataclass
class _Active:
    """One running generation of remote control."""

    generation: int
    host: str
    key: str
    server: asyncio.base_events.Server
    #: Remote session -> the client address that redeemed it.
    sessions: dict[str, str] = field(default_factory=dict)
    transports: "weakref.WeakSet[asyncio.BaseTransport]" = field(
        default_factory=weakref.WeakSet
    )


class RemoteControl:
    """The LAN listener's lifecycle, credential and remote sessions.

    :meth:`attach` hands it the running uvicorn server; :meth:`start` and
    :meth:`stop` then run on that server's event loop (from async endpoints),
    so the LAN listener shares the loop, the app and its live conversations.
    """

    def __init__(
        self,
        port: int,
        *,
        host_resolver: Callable[[], str] = primary_lan_host,
        binder: Callable[[str, int], socket.socket] = bind_listener,
        credential_factory: Callable[[], str] = new_credential,
        clock: Callable[[], float] = time.monotonic,
        same_host: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.port = port
        self.same_host = same_host or is_same_host
        self._host_resolver = host_resolver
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
        self.failed_attempts = 0
        self.last_failure_from: str | None = None

    def attach(self, server: Any) -> None:
        """Serve LAN connections with ``server`` (a ``uvicorn.Server``)."""
        self._server = server

    def snapshot(self, *, manage: bool, reveal: bool = True) -> dict[str, object]:
        """What the Remote control sheet shows.

        Only a loopback page (``manage``) gets the share URL and its QR, and
        only when it asks to ``reveal`` them (the open sheet): a phone already
        holds the credential and cannot start or stop.
        """
        active = self._active
        url = share_url(active.host, self.port, active.key) if active else None
        return {
            "state": "running" if active else "failed" if self._error else "stopped",
            "error": self._error,
            "manage": manage,
            "origin": http_origin(active.host, self.port) if active else None,
            "share_url": url if manage and reveal else None,
            "qr": qr_data_uri(url) if manage and reveal and url else None,
            "failed_attempts": self.failed_attempts,
            "last_failure_from": self.last_failure_from,
        }

    async def start(self) -> None:
        """Start the LAN listener with a fresh credential; a no-op if running."""
        async with self._lock:
            if self._active is not None:
                return
            if self._server is None:
                raise RemoteControlError("remote control is not attached to a server")
            try:
                host = usable_lan_address(self._host_resolver())
                listener = self._binder(host, self.port)
            except RemoteControlError as exc:
                self._error = str(exc)
                raise
            # The LAN listener reuses uvicorn internals; fail with a clear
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
                listener.close()
                self._error = (
                    "remote control does not support this uvicorn version "
                    f"(missing {', '.join(missing)})"
                )
                raise RemoteControlError(self._error)
            self._generation += 1
            generation = self._generation
            transports: weakref.WeakSet[asyncio.BaseTransport] = weakref.WeakSet()
            config = copy.copy(self._server.config)
            config.loaded_app = RemoteGate(
                self._server.config.loaded_app, self, generation, host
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
                listener.close()
                self._error = f"could not serve on {host}:{self.port}: {exc}"
                raise RemoteControlError(self._error) from None
            # Uvicorn's shutdown closes the servers it lists; without this a
            # reconnecting phone would keep the process from stopping.
            self._server.servers.append(server)
            self._active = _Active(
                generation, host, self._credential_factory(), server, {}, transports
            )
            self._error = None
            self._failures.clear()
            self.failed_attempts = 0
            self.last_failure_from = None

    async def stop(self) -> None:
        """Revoke the credential and its sessions and close the LAN listener."""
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

        Failures are counted per client address and logged with that address,
        never with what was sent. Past :data:`MAX_FAILURES` within
        :data:`FAILURE_WINDOW` a client gets :class:`TooManyAttempts`, even
        with the right credential, until the window passes.
        """
        active = self._active
        if active is None:
            return None
        now = self._clock()
        recent = [t for t in self._failures.pop(client, []) if now - t < FAILURE_WINDOW]
        if recent:
            self._failures[client] = recent
        if len(recent) >= MAX_FAILURES:
            raise TooManyAttempts
        # surrogatepass: a lone surrogate in the posted JSON is a wrong key,
        # not a 500 that skips the failure count.
        sent = key.encode("utf-8", "surrogatepass")
        if not secrets.compare_digest(sent, active.key.encode()):
            recent.append(now)
            self._failures[client] = recent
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


#: Reachable on the LAN listener without a remote session.
_PUBLIC_PATHS = {"/", "/ui", "/health", SESSION_PATH}
_PUBLIC_PREFIXES = ("/ui/assets/", "/ui/approval-assets/")
#: Never reachable on the LAN listener.
_LOOPBACK_ONLY = ("/ui/login", "/requests", "/api/asker")


class RemoteGate:
    """The ASGI app the LAN listener serves; see the module docstring."""

    def __init__(
        self, app: ASGIApp, remote: RemoteControl, generation: int, host: str
    ) -> None:
        self.app = app
        self.remote = remote
        self.generation = generation
        self.host = host
        self.authority = http_origin(host, remote.port).removeprefix("http://")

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
        if host.lower() != self.authority.lower():
            await _refuse(scope, receive, send, 400, "invalid host header")
            return
        client = scope["client"][0] if scope.get("client") else ""
        # Programs on this computer must not pass as a phone: they could read
        # the terminal QR or the copied link, or replay a phone's cookie.
        if not client or self.remote.same_host(client, self.host):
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
            {**scope, "headers": kept, REMOTE_SCOPE: self.host}, receive, send
        )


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
