"""Remote control: the LAN listener, its credential and the phone's sign-in.

The service runs for real (uvicorn in a thread). The "LAN" listener is bound
on loopback by an injected binder, while the share URL and the Host the gate
pins use a private address from the injected resolver, so no test depends on
this machine's network.
"""

import asyncio
import ipaddress
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn
import websockets.sync.client
import websockets.sync.connection
from websockets.exceptions import ConnectionClosed

from clauz3.approvals.login_links import APPROVER_SESSION_COOKIE
from clauz3.approvals.remote import (
    MAX_FAILURES,
    Interface,
    RemoteAwareServer,
    RemoteControl,
    RemoteControlError,
    Route,
    usable_lan_address,
)
from clauz3.approvals.service import create_approval_app
from clauz3.approvals.tailscale import CliResult, FakeCli, Tailscale
from clauz3.sessions.chat import ChatConfig

ROOT = Path(__file__).parents[1]
EMAIL = ROOT / "examples/email"

LAN = "10.11.12.13"
DECIDE = "local-decision-key"


@dataclass
class Service:
    port: int
    remote: RemoteControl
    lan_ports: list[int]
    server: uvicorn.Server
    thread: threading.Thread

    @property
    def local(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def lan(self, *, cookies: dict[str, str] | None = None) -> httpx.Client:
        """A client that reaches the LAN listener as a phone would address it."""
        return httpx.Client(
            base_url=f"http://127.0.0.1:{self.lan_ports[-1]}",
            headers={"Host": f"{LAN}:{self.port}"},
            cookies=cookies,
            trust_env=False,
            # CI and loaded hosts can be slow; a timeout here is not the test.
            timeout=30,
        )

    def manage(self, action: str) -> httpx.Response:
        return httpx.post(
            f"{self.local}/api/remote/{action}",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )


def _loopback_binder(ports: list[int]):  # type: ignore[no-untyped-def]
    def bind(host: str, port: int) -> socket.socket:
        assert host in {LAN, "127.0.0.1"}
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        ports.append(listener.getsockname()[1])
        return listener

    return bind


@contextmanager
def _serve(
    *, same_host: bool = False, cli: FakeCli | None = None, **app_options: Any
) -> Iterator[Service]:
    """The service; its "LAN" listener is on loopback, so by default the
    same-host refusal is off and these test clients count as phones.
    Tailscale is a fake ``cli``, absent unless given."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    lan_ports: list[int] = []
    remote = RemoteControl(
        port,
        host_resolver=lambda: LAN,
        interfaces=lambda: [Interface("en0", LAN)],
        tailscale=Tailscale(cli or FakeCli(installed=False)),
        binder=_loopback_binder(lan_ports),
        same_host=None if same_host else (lambda client, host: False),
    )
    app = create_approval_app(
        auth_token="submit-key",
        decision_token=DECIDE,
        allowed_hosts=["127.0.0.1"],
        remote=remote,
        **app_options,
    )
    server = RemoteAwareServer(uvicorn.Config(app, log_level="warning"), remote)
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        while not server.started:
            time.sleep(0.01)
        yield Service(port, remote, lan_ports, server, thread)
    finally:
        # Also when a test fails: a live server thread would hang pytest.
        server.should_exit = True
        thread.join(10)
        listener.close()


@pytest.fixture
def service() -> Iterator[Service]:
    with _serve() as running:
        yield running


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Service]:
    """The service with the browser workspace, as `clauz3 ui` runs it."""
    with _serve(chat_config=_workspace_config(tmp_path)) as running:
        yield running


@pytest.fixture
def tailscale_workspace(tmp_path: Path) -> Iterator[Service]:
    """The workspace, with a logged-in fake Tailscale."""
    with _serve(chat_config=_workspace_config(tmp_path), cli=FakeCli()) as running:
        yield running


def _workspace_config(tmp_path: Path) -> ChatConfig:
    return ChatConfig(
        command=[sys.executable, str(ROOT / "tests/fixtures/workspace_agent.py")],
        cwd=str(EMAIL),
        bridge=[
            sys.executable,
            "-P",
            "-m",
            "clauz3.sessions.tools",
            str(EMAIL),
            str(EMAIL / "cz3tools/email/trusted"),
        ],
        runner_env={},
        status_file=str(tmp_path / "runs.json"),
        history_file=str(tmp_path / "conversations.sqlite"),
        libraries=["email"],
    )


def _expect_closed(socket_: websockets.sync.connection.Connection) -> None:
    """The socket closes within seconds (the server sends state every 0.5 s)."""
    deadline = time.monotonic() + 10
    with pytest.raises(ConnectionClosed):
        while time.monotonic() < deadline:
            socket_.recv(timeout=10)
        raise AssertionError("the socket stayed open")


def _phone_socket(
    service: Service, cookie: str | None
) -> websockets.sync.client.ClientConnection:
    headers = {"Origin": f"http://{LAN}:{service.port}"}
    if cookie is not None:
        headers["Cookie"] = f"{APPROVER_SESSION_COOKIE}={cookie}"
    return websockets.sync.client.connect(
        f"ws://{LAN}:{service.port}/api/chat/acp",
        sock=socket.create_connection(("127.0.0.1", service.lan_ports[-1])),
        additional_headers=headers,
        open_timeout=10,
    )


def _key(share_url: str) -> str:
    fragment = urlsplit(share_url).fragment
    assert fragment.startswith("key=")
    return fragment.removeprefix("key=")


def _sign_in(service: Service, key: str) -> httpx.Response:
    with service.lan() as phone:
        return phone.post(
            "/ui/remote/session",
            json={"key": key},
            headers={"Origin": f"http://{LAN}:{service.port}"},
        )


# ── address filtering ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "address", ["192.168.1.23", "10.0.0.7", "172.16.4.2", "fd12:3456::1"]
)
def test_private_lan_addresses_are_usable(address: str) -> None:
    assert usable_lan_address(address) == address


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "0.0.0.0",
        "::",
        "169.254.10.1",
        "fe80::1",
        "224.0.0.251",
        "ff02::1",
        "8.8.8.8",
        "2001:4860:4860::8888",
        "100.100.1.1",  # CGNAT (and Tailscale): shared, not private
        "laptop.local",
    ],
)
def test_other_addresses_are_refused(address: str) -> None:
    with pytest.raises(RemoteControlError):
        usable_lan_address(address)


def test_a_refused_address_fails_start_and_keeps_loopback(service: Service) -> None:
    service.remote._host_resolver = lambda: "8.8.8.8"
    service.remote._interfaces = lambda: [Interface("en0", "8.8.8.8")]
    response = service.manage("start")
    assert response.status_code == 409
    assert "network address is public (8.8.8.8)" in response.json()["detail"]
    status = httpx.get(
        f"{service.local}/api/remote",
        headers={"Authorization": f"Bearer {DECIDE}"},
        trust_env=False,
    ).json()
    assert status["state"] == "failed"
    assert httpx.get(f"{service.local}/health", trust_env=False).status_code == 200


# ── lifecycle ─────────────────────────────────────────────────────────────────


def test_off_by_default(service: Service) -> None:
    status = httpx.get(
        f"{service.local}/api/remote",
        headers={"Authorization": f"Bearer {DECIDE}"},
        trust_env=False,
    ).json()
    assert status["state"] == "stopped"
    assert status["share_url"] is None
    assert service.lan_ports == []


def test_start_stop_restart_rotates_the_credential(service: Service) -> None:
    started = service.manage("start").json()
    assert started["state"] == "running"
    assert started["origin"] == f"http://{LAN}:{service.port}"
    assert started["qr"].startswith("data:image/svg+xml;base64,")
    first = _key(started["share_url"])
    assert len(first) >= 32  # 192+ bits, URL-safe base64
    assert first != DECIDE

    signed_in = _sign_in(service, first)
    assert signed_in.status_code == 200
    phone_cookie = {APPROVER_SESSION_COOKIE: signed_in.cookies[APPROVER_SESSION_COOKIE]}
    with service.lan(cookies=phone_cookie) as phone:
        assert phone.get("/api/requests").status_code == 200

    first_port = service.lan_ports[-1]
    assert service.manage("stop").json()["state"] == "stopped"
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{first_port}/health", trust_env=False)
    # Loopback never stopped.
    assert httpx.get(f"{service.local}/health", trust_env=False).status_code == 200

    restarted = service.manage("start").json()
    second = _key(restarted["share_url"])
    assert second != first
    assert _sign_in(service, first).status_code == 401
    with service.lan(cookies=phone_cookie) as phone:
        assert phone.get("/api/requests").status_code == 401
    assert _sign_in(service, second).status_code == 200


def test_stop_does_not_sign_out_the_local_browser(service: Service) -> None:
    with httpx.Client(base_url=service.local, trust_env=False) as local:
        local.get(f"/ui/login?key={DECIDE}")
        service.manage("start")
        service.manage("stop")
        assert local.get("/api/remote").status_code == 200


def test_starting_twice_keeps_the_running_credential(service: Service) -> None:
    first = service.manage("start").json()["share_url"]
    assert service.manage("start").json()["share_url"] == first


# ── the gate and the fragment bootstrap ───────────────────────────────────────


def test_sign_in_page_bootstraps_from_the_fragment(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        page = phone.get("/")
        assert page.status_code == 401
        assert '<script src="/ui/assets/remote-login.js">' in page.text
        script = phone.get("/ui/assets/remote-login.js")
        assert script.status_code == 200
        assert "/ui/remote/session" in script.text


def test_lan_requests_need_a_remote_session(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        assert phone.get("/api/requests").status_code == 401
        assert phone.get("/ui/rows").status_code == 401
        # The local key does not work remotely, as a header or a sign-in link.
        bearer = {"Authorization": f"Bearer {DECIDE}"}
        assert phone.get("/api/remote", headers=bearer).status_code == 401
        assert phone.get(f"/ui/login?key={DECIDE}").status_code == 403


def test_a_local_session_cookie_is_not_accepted_remotely(service: Service) -> None:
    with httpx.Client(base_url=service.local, trust_env=False) as local:
        local.get(f"/ui/login?key={DECIDE}")
        local_session = local.cookies[APPROVER_SESSION_COOKIE]
    service.manage("start")
    with service.lan(cookies={APPROVER_SESSION_COOKIE: local_session}) as phone:
        assert phone.get("/api/requests").status_code == 401


def test_the_lan_listener_pins_its_host(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        for host in ["127.0.0.1", f"127.0.0.1:{service.port}", "evil.example"]:
            assert phone.get("/health", headers={"Host": host}).status_code == 400


def test_a_phone_cannot_manage_remote_control(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    cookie = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    origin = {"Origin": f"http://{LAN}:{service.port}"}
    with service.lan(cookies={APPROVER_SESSION_COOKIE: cookie}) as phone:
        assert phone.post("/api/remote/stop", headers=origin).status_code == 403
        assert phone.post("/api/remote/start", headers=origin).status_code == 403
        # Status, but not the share URL: the phone already has it.
        status = phone.get("/api/remote").json()
        assert status["state"] == "running"
        assert status["manage"] is False
        assert status["share_url"] is None and status["qr"] is None
        # Nor submit programs as the runner would.
        assert phone.post("/api/requests", json={}).status_code == 403
        # Nor attest who asked: only the local host does.
        asker = phone.post("/api/asker", json={"asker": None}, headers=origin)
        assert asker.status_code == 403


def test_exchange_checks_origin(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    with service.lan() as phone:
        for headers in [{}, {"Origin": "http://evil.example"}]:
            response = phone.post(
                "/ui/remote/session", json={"key": key}, headers=headers
            )
            assert response.status_code == 403


def test_exchange_is_unavailable_on_loopback(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    response = httpx.post(
        f"{service.local}/ui/remote/session",
        json={"key": key},
        headers={"Origin": service.local},
        trust_env=False,
    )
    assert response.status_code == 404


def test_session_cookie_is_http_only_and_strict(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    header = _sign_in(service, key).headers["set-cookie"].lower()
    assert "httponly" in header
    assert "samesite=strict" in header


def test_failed_attempts_are_rate_limited_and_logged(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    key = _key(service.manage("start").json()["share_url"])
    caplog.set_level(logging.WARNING, logger="clauz3.approvals.remote")
    for _ in range(MAX_FAILURES):
        assert _sign_in(service, "wrong-" + key).status_code == 401
    # Locked out for the window, even with the right key.
    assert _sign_in(service, key).status_code == 429
    status = httpx.get(
        f"{service.local}/api/remote",
        headers={"Authorization": f"Bearer {DECIDE}"},
        trust_env=False,
    ).json()
    assert status["failed_attempts"] == MAX_FAILURES
    assert status["last_failure_from"] == "127.0.0.1"
    rejections = [r for r in caplog.records if "rejected a sign-in" in r.message]
    assert len(rejections) == MAX_FAILURES
    assert all(key not in r.getMessage() for r in caplog.records)


def test_rate_limit_window_passes() -> None:
    now = [0.0]
    remote = RemoteControl(1, clock=lambda: now[0])
    remote._active = type(  # a running generation without a listener
        "A",
        (),
        {
            "key": "right",
            "sessions": {},
            "generation": 1,
            "route": Route("lan", "192.168.1.2", "http://192.168.1.2:1"),
        },
    )()
    for _ in range(MAX_FAILURES):
        assert remote.redeem("wrong", "10.0.0.9") is None
    now[0] += 61
    assert remote.redeem("right", "10.0.0.9") is not None


# ── no credential in logs or terminal output ──────────────────────────────────


def test_credential_never_reaches_logs_or_stderr(
    service: Service,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    from clauz3.sessions.launcher import _start_remote

    caplog.set_level(logging.DEBUG)
    # The launcher's --remote path, with stderr redirected (not a terminal).
    _start_remote(service.local, DECIDE, show_qr=True)
    key = _key(service.remote.snapshot(manage=True)["share_url"])  # type: ignore[arg-type]
    _sign_in(service, key)
    _sign_in(service, "wrong")
    service.manage("stop")
    out, err = capfd.readouterr()
    assert f"Remote control: on at http://{LAN}:{service.port}" in err
    assert "Remote control sheet" in err
    for text in [out, err, caplog.text]:
        assert key not in text
        assert "#key=" not in text


def test_launcher_reports_a_refused_start(
    service: Service, capfd: pytest.CaptureFixture[str]
) -> None:
    from clauz3.sessions.launcher import _start_remote

    service.remote._host_resolver = lambda: "127.0.0.1"
    service.remote._interfaces = lambda: []
    _start_remote(service.local, DECIDE, show_qr=True)
    assert "Remote control did not start: " in (err := capfd.readouterr().err)
    assert "no usable network address (127.0.0.1 is loopback)" in err


# ── command line ──────────────────────────────────────────────────────────────


def test_ui_offers_remote_and_no_qr(capsys: pytest.CaptureFixture[str]) -> None:
    from clauz3.cli import main

    with pytest.raises(SystemExit):
        main(["ui", "--help"])
    help_text = capsys.readouterr().out
    assert "--remote" in help_text
    assert "--no-qr" in help_text


def test_remote_cannot_be_combined_with_a_direct_bind(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.cli import main

    assert main(["ui", "--remote", "--host", "0.0.0.0", "--no-browser"]) == 2
    assert "cannot be combined with --host" in capsys.readouterr().err


# ── a phone's chat socket and decisions ───────────────────────────────────────


def test_a_phone_decides_through_the_lan_listener(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    cookie = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    threading.Thread(
        target=httpx.post,
        args=(f"{service.local}/requests",),
        kwargs={
            "json": {"program_sha256": "abc123"},
            "headers": {"Authorization": "Bearer submit-key"},
            "trust_env": False,
            "timeout": 30,
        },
        daemon=True,
    ).start()
    with service.lan(cookies={APPROVER_SESSION_COOKIE: cookie}) as phone:
        for _ in range(200):
            if phone.get("/api/requests").json():
                break
            time.sleep(0.02)
        decision = {"decision": "approved_once"}
        lan = {"Origin": f"http://{LAN}:{service.port}"}
        wrong = {"Origin": "http://evil.example"}
        url = "/api/requests/clr_abc123/decision"
        assert phone.post(url, json=decision, headers=wrong).status_code == 403
        assert phone.post(url, json=decision, headers=lan).status_code == 200
        assert phone.get("/api/requests/clr_abc123").json()["status"] == "approved"


def test_a_phone_chat_socket_needs_a_remote_session(workspace: Service) -> None:
    workspace.manage("start")
    with _phone_socket(workspace, None) as socket_, pytest.raises(ConnectionClosed):
        socket_.recv(timeout=10)
    assert socket_.close_code == 1008


def test_stop_closes_a_phone_chat_socket_promptly(workspace: Service) -> None:
    key = _key(workspace.manage("start").json()["share_url"])
    cookie = _sign_in(workspace, key).cookies[APPROVER_SESSION_COOKIE]
    with _phone_socket(workspace, cookie) as phone:
        assert json.loads(phone.recv(timeout=20))["method"] == "clauz3/restore"
        started = time.monotonic()
        assert workspace.manage("stop").json()["state"] == "stopped"
        assert time.monotonic() - started < 5
        _expect_closed(phone)


def test_a_revoked_session_gets_nothing_on_a_live_socket(workspace: Service) -> None:
    key = _key(workspace.manage("start").json()["share_url"])
    cookie = _sign_in(workspace, key).cookies[APPROVER_SESSION_COOKIE]
    with _phone_socket(workspace, cookie) as phone:
        assert json.loads(phone.recv(timeout=20))["method"] == "clauz3/restore"
        # Revoke the session without closing the transport, as a race with
        # Stop could: the next message is refused.
        workspace.remote._active.sessions.clear()  # type: ignore[union-attr]
        phone.send(json.dumps({"method": "session/prompt", "params": {"prompt": "x"}}))
        _expect_closed(phone)
        assert phone.close_code == 1008


def test_exchange_rejects_a_malformed_body(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        response = phone.post(
            "/ui/remote/session",
            content=b"{not json",
            headers={
                "Origin": f"http://{LAN}:{service.port}",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 400


def test_launcher_survives_an_unreachable_service(
    capfd: pytest.CaptureFixture[str],
) -> None:
    from clauz3.sessions.launcher import _start_remote

    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    _start_remote(f"http://127.0.0.1:{port}", DECIDE, show_qr=True)
    assert "Remote control did not start:" in capfd.readouterr().err


@pytest.mark.parametrize(
    "siblings",
    [
        "a<b=1",  # a name SimpleCookie refuses outright
        "other=a b",  # a value with a space
        "path=/x",  # a reserved attribute name
        "theme=été",  # non-ASCII
    ],
)
def test_odd_sibling_cookies_neither_crash_nor_hide_the_session(
    service: Service, siblings: str
) -> None:
    key = _key(service.manage("start").json()["share_url"])
    session = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    with service.lan() as phone:
        page = phone.get("/", headers={b"Cookie": siblings.encode()})
        assert page.status_code == 401  # the sign-in page, not a 500
        header = f"{siblings}; {APPROVER_SESSION_COOKIE}={session}"
        response = phone.get("/api/requests", headers={b"Cookie": header.encode()})
        assert response.status_code == 200


def test_lifecycle_needs_this_exact_origin(service: Service) -> None:
    with httpx.Client(base_url=service.local, trust_env=False) as local:
        local.get(f"/ui/login?key={DECIDE}")
        other_port = {"Origin": "http://127.0.0.1:3000"}
        assert local.post("/api/remote/start", headers=other_port).status_code == 403
        same = {"Origin": service.local}
        assert local.post("/api/remote/start", headers=same).status_code == 200


def test_a_page_on_another_lan_port_cannot_decide(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    cookie = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    with service.lan(cookies={APPROVER_SESSION_COOKIE: cookie}) as phone:
        for origin in [f"http://{LAN}:3000", f"http://{LAN}"]:
            response = phone.post(
                "/api/requests/clr_x/decision",
                json={"decision": "approved_once"},
                headers={"Origin": origin},
            )
            assert response.status_code == 403
            response = phone.post(
                "/api/profile/disable", json={"id": "x"}, headers={"Origin": origin}
            )
            assert response.status_code == 403


def test_exchange_caps_its_body(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        response = phone.post(
            "/ui/remote/session",
            json={"key": "x" * 10_000},
            headers={"Origin": f"http://{LAN}:{service.port}"},
        )
    assert response.status_code == 413


def test_shutdown_closes_the_lan_listener(workspace: Service) -> None:
    key = _key(workspace.manage("start").json()["share_url"])
    cookie = _sign_in(workspace, key).cookies[APPROVER_SESSION_COOKIE]
    lan_port = workspace.lan_ports[-1]
    with _phone_socket(workspace, cookie) as phone:
        assert json.loads(phone.recv(timeout=20))["method"] == "clauz3/restore"
        workspace.server.should_exit = True
        _expect_closed(phone)
    # The phone would reconnect at once; the LAN listener must be gone.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", lan_port)) != 0:
                break
        time.sleep(0.05)
    else:
        raise AssertionError("the LAN listener still accepts after shutdown")
    workspace.thread.join(15)
    assert not workspace.thread.is_alive()


def test_doctests() -> None:
    import doctest

    from clauz3.approvals import qr, remote, tailscale

    for module in [remote, qr, tailscale]:
        assert doctest.testmod(module).failed == 0


# ── programs on this computer cannot pass as a phone ──────────────────────────


def test_same_host_clients_are_refused_on_the_lan_listener() -> None:
    with _serve(same_host=True) as running:
        key = _key(running.manage("start").json()["share_url"])
        with running.lan() as local_program:
            assert local_program.get("/").status_code == 403
            response = local_program.post(
                "/ui/remote/session",
                json={"key": key},
                headers={"Origin": f"http://{LAN}:{running.port}"},
            )
            assert response.status_code == 403
        assert running.remote.snapshot(manage=True)["failed_attempts"] == 0


def test_a_session_works_only_from_the_address_that_redeemed_it() -> None:
    remote = RemoteControl(1)
    remote._active = type(  # a running generation without a listener
        "A",
        (),
        {
            "key": "right",
            "sessions": {},
            "generation": 1,
            "route": Route("lan", "192.168.1.2", "http://192.168.1.2:1"),
        },
    )()
    session = remote.redeem("right", "192.168.1.40")
    assert session is not None
    assert remote.has_session(session, "192.168.1.40")
    assert not remote.has_session(session, "192.168.1.41")


def test_a_phone_cookie_is_no_credential_on_loopback(workspace: Service) -> None:
    key = _key(workspace.manage("start").json()["share_url"])
    cookie = _sign_in(workspace, key).cookies[APPROVER_SESSION_COOKIE]
    jar = {APPROVER_SESSION_COOKIE: cookie}
    origin = {"Origin": workspace.local}
    with httpx.Client(base_url=workspace.local, cookies=jar, trust_env=False) as local:
        assert local.get("/api/remote").status_code == 401
        assert local.post("/api/remote/stop", headers=origin).status_code == 401
        assert local.post("/api/remote/start", headers=origin).status_code == 401
        decision = local.post(
            "/api/requests/clr_x/decision",
            json={"decision": "approved_once"},
            headers=origin,
        )
        assert decision.status_code == 401
        assert local.get("/ui").status_code == 401
    with (
        websockets.sync.client.connect(
            workspace.local.replace("http://", "ws://") + "/api/chat/acp",
            additional_headers={
                "Origin": workspace.local,
                "Cookie": f"{APPROVER_SESSION_COOKIE}={cookie}",
            },
        ) as local_socket,
        pytest.raises(ConnectionClosed),
    ):
        local_socket.recv(timeout=10)
    assert local_socket.close_code == 1008
    # The phone itself, on the LAN listener, still works.
    with workspace.lan(cookies=jar) as phone:
        assert phone.get("/api/requests").status_code == 200


def test_any_address_this_host_owns_counts_as_same_host() -> None:
    from clauz3.approvals.remote import is_same_host

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("no network route to find a non-loopback local address")
        local = probe.getsockname()[0]
    if ipaddress.ip_address(local).is_loopback:
        pytest.skip("no non-loopback local address")
    # Not the LAN address the listener uses, but still this computer.
    assert is_same_host(local, "10.255.0.1")
    assert not is_same_host("192.0.2.77", "10.255.0.1")


def test_stop_clears_the_failed_attempt_count(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    _sign_in(service, "wrong-" + key)
    assert service.manage("stop").json()["failed_attempts"] == 0


def test_a_lone_surrogate_key_is_a_counted_failure(service: Service) -> None:
    service.manage("start")
    with service.lan() as phone:
        response = phone.post(
            "/ui/remote/session",
            content=b'{"key": "\\ud800"}',
            headers={
                "Origin": f"http://{LAN}:{service.port}",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 401
    assert service.remote.snapshot(manage=True)["failed_attempts"] == 1


def test_the_badge_status_omits_the_share_url(service: Service) -> None:
    service.manage("start")
    bearer = {"Authorization": f"Bearer {DECIDE}"}
    badge = httpx.get(f"{service.local}/api/remote", headers=bearer, trust_env=False)
    assert badge.json()["state"] == "running"
    assert badge.json()["share_url"] is None and badge.json()["qr"] is None
    sheet = httpx.get(
        f"{service.local}/api/remote?details=1", headers=bearer, trust_env=False
    )
    assert sheet.json()["share_url"].startswith(f"http://{LAN}")


# ── availability: Start is offered only when it can work ──────────────────────

PUBLIC = "198.128.28.29"
BRIDGE = Interface("bridge100", "192.168.64.1")


def _remote(
    default: str | None, interfaces: list[Interface], cli: FakeCli
) -> RemoteControl:
    return RemoteControl(
        8765,
        host_resolver=lambda: default,
        interfaces=lambda: interfaces,
        tailscale=Tailscale(cli),
    )


@pytest.mark.parametrize(
    ("default", "interfaces", "address", "reason"),
    [
        pytest.param(
            PUBLIC,
            [Interface("en0", PUBLIC), BRIDGE],
            None,
            f"network address is public ({PUBLIC}), so remote control can't "
            "listen safely here",
            id="public-only",
        ),
        pytest.param(
            None,
            [BRIDGE],
            None,
            "only private address (192.168.64.1) belongs to a virtual network "
            "(bridge100)",
            id="bridge-only",
        ),
        pytest.param(
            "192.168.64.1",
            [BRIDGE, Interface("vmnet8", "172.16.5.1")],
            None,
            "virtual network (bridge100)",
            id="default-route-on-a-bridge",
        ),
        pytest.param(
            "192.168.1.23",
            [Interface("en0", "192.168.1.23"), BRIDGE],
            "192.168.1.23",
            None,
            id="private",
        ),
        pytest.param(
            PUBLIC,
            [Interface("en0", PUBLIC), Interface("gpd0", "10.8.0.5")],
            None,
            "network address is public",
            id="vpn-adapter-with-an-unlisted-name",
        ),
        pytest.param(
            PUBLIC,
            [Interface("en0", PUBLIC), Interface("ts0", "fd7a:115c:a1e0::1")],
            None,
            "network address is public",
            id="tailnet-ula-on-an-unlisted-name",
        ),
        pytest.param(
            PUBLIC,
            [Interface("en0", PUBLIC), BRIDGE, Interface("en1", "172.20.10.2")],
            "172.20.10.2",
            None,
            id="public-ethernet-plus-hotspot",
        ),
        pytest.param(
            PUBLIC,
            [Interface("eth0", PUBLIC), Interface("usb0", "192.168.42.129")],
            "192.168.42.129",
            None,
            id="public-ethernet-plus-usb-tethering",
        ),
        pytest.param(
            "fd7a:115c:a1e0::1",
            [],
            None,
            "virtual network (unknown interface)",
            id="private-default-not-listed",
        ),
    ],
)
def test_lan_availability(
    default: str | None,
    interfaces: list[Interface],
    address: str | None,
    reason: str | None,
) -> None:
    lan = _remote(default, interfaces, FakeCli(installed=False)).availability()["lan"]
    assert isinstance(lan, dict)
    assert lan["ok"] is (address is not None)
    assert lan["address"] == address
    if reason is None:
        assert lan["reason"] is None
    else:
        assert reason in lan["reason"]


@pytest.mark.parametrize(
    ("cli", "ok", "reason"),
    [
        pytest.param(FakeCli(), True, None, id="logged-in"),
        pytest.param(FakeCli(installed=False), False, "isn't installed", id="absent"),
        pytest.param(
            FakeCli(status={"BackendState": "NeedsLogin"}),
            False,
            "not connected (NeedsLogin)",
            id="logged-out",
        ),
        pytest.param(
            FakeCli(status={"BackendState": "Running", "Self": {"DNSName": ""}}),
            False,
            "MagicDNS",
            id="no-magicdns",
        ),
    ],
)
def test_tailscale_availability(cli: FakeCli, ok: bool, reason: str | None) -> None:
    tailscale = _remote(PUBLIC, [], cli).availability()["tailscale"]
    assert isinstance(tailscale, dict)
    assert tailscale["ok"] is ok
    if ok:
        assert tailscale["name"] == "mac.tail1234.ts.net"
        assert tailscale["commands"] == [
            "tailscale serve --bg 8765",
            "clauz3 ui --port 8765 --allowed-host mac.tail1234.ts.net",
        ]
    else:
        assert reason in tailscale["reason"]
        assert tailscale["commands"] == []
    # Checking never changes Tailscale's settings.
    assert all(call[:2] == ["status", "--json"] for call in cli.calls)


def test_a_slow_tailscale_status_is_reported_not_raised() -> None:
    from clauz3.approvals.tailscale import CliResult

    status = Tailscale(lambda args, timeout: CliResult(-1, "", "timed out")).status()
    assert not status.ok
    assert "timed out" in (status.reason or "")


def test_the_sheet_gets_availability_only_while_stopped(service: Service) -> None:
    bearer = {"Authorization": f"Bearer {DECIDE}"}
    stopped = httpx.get(f"{service.local}/api/remote", headers=bearer, trust_env=False)
    availability = stopped.json()["availability"]
    assert availability["lan"] == {
        "ok": True,
        "address": LAN,
        "interface": "en0",
        "reason": None,
    }
    assert availability["tailscale"]["ok"] is False
    key = _key(service.manage("start").json()["share_url"])
    running = httpx.get(f"{service.local}/api/remote", headers=bearer, trust_env=False)
    assert running.json()["availability"] is None
    cookie = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    with service.lan(cookies={APPROVER_SESSION_COOKIE: cookie}) as phone:
        assert phone.get("/api/remote").json()["availability"] is None


def test_start_refuses_a_virtual_bridge(service: Service) -> None:
    service.remote._host_resolver = lambda: None
    service.remote._interfaces = lambda: [BRIDGE]
    response = service.manage("start")
    assert response.status_code == 409
    assert "virtual network (bridge100)" in response.json()["detail"]
    assert service.lan_ports == []


# ── remote control through tailscale serve ────────────────────────────────────

TAILNET = "mac.tail1234.ts.net"
TAILNET_PHONE = "100.101.1.2"


def _through_tailscale(
    running: Service, *, forwarded: str | None = TAILNET_PHONE, **kwargs: Any
) -> httpx.Client:
    """A client that reaches the remote listener as tailscaled forwards it."""
    headers = {"Host": f"{TAILNET}:{running.port}", "X-Forwarded-Proto": "https"}
    if forwarded is not None:
        headers["X-Forwarded-For"] = forwarded
    return httpx.Client(
        base_url=f"http://127.0.0.1:{running.lan_ports[-1]}",
        headers=headers,
        trust_env=False,
        **kwargs,
    )


def test_tailscale_serve_lifecycle() -> None:
    cli = FakeCli()
    with _serve(cli=cli, same_host=True) as running:
        started = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        ).json()
        origin = f"https://{TAILNET}:{running.port}"
        assert started["state"] == "running" and started["via"] == "tailscale"
        assert started["origin"] == origin
        assert started["share_url"].startswith(origin + "/#key=")
        assert cli.served == {running.port}
        assert [
            "serve",
            "--bg",
            f"--https={running.port}",
            f"http://127.0.0.1:{running.lan_ports[-1]}",
        ] in cli.calls
        key = _key(started["share_url"])
        # The same-host refusal cannot apply (tailscaled is on loopback):
        # the phone's tailnet address comes from X-Forwarded-For.
        with _through_tailscale(running) as phone:
            assert phone.get("/api/requests").status_code == 401
            signed = phone.post(
                "/ui/remote/session", json={"key": key}, headers={"Origin": origin}
            )
            assert signed.status_code == 200
            assert "secure" in signed.headers["set-cookie"].lower()
            cookie = signed.cookies[APPROVER_SESSION_COOKIE]
        jar = {APPROVER_SESSION_COOKIE: cookie}
        with _through_tailscale(running, cookies=jar) as phone:
            assert phone.get("/api/requests").status_code == 200
            assert phone.post("/api/remote/stop").status_code == 403
        # Bound to the tailnet address that redeemed it.
        with _through_tailscale(running, forwarded="100.101.1.3", cookies=jar) as other:
            assert other.get("/api/requests").status_code == 401
        with _through_tailscale(running, forwarded=None) as unproxied:
            assert unproxied.get("/").status_code == 403
        with httpx.Client(
            base_url=f"http://127.0.0.1:{running.lan_ports[-1]}",
            headers={"Host": f"{LAN}:{running.port}", "X-Forwarded-For": "1.2.3.4"},
            trust_env=False,
        ) as wrong_host:
            assert wrong_host.get("/").status_code == 400
        stopped = running.manage("stop").json()
        assert stopped["state"] == "stopped"
        assert cli.served == set()
        assert ["serve", f"--https={running.port}", "off"] in cli.calls


@pytest.mark.parametrize(
    ("cli", "detail"),
    [
        pytest.param(FakeCli(installed=False), "isn't installed", id="absent"),
        pytest.param(
            FakeCli(status={"BackendState": "Stopped"}), "not connected", id="down"
        ),
        pytest.param(FakeCli(served={0}), "already serves", id="port-taken"),
        pytest.param(
            FakeCli(serve_error="Serve is not enabled on your tailnet."),
            "Serve is not enabled",
            id="serve-disabled",
        ),
    ],
)
def test_tailscale_start_refusals(cli: FakeCli, detail: str) -> None:
    with _serve(cli=cli) as running:
        if cli.served:
            cli.served = {running.port}  # someone else's entry on our port
        response = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert response.status_code == 409
        assert detail in response.json()["detail"]
        assert running.remote.snapshot(manage=True)["state"] == "failed"
        # Never removes or replaces an entry it did not make.
        assert not any(call[-1] == "off" for call in cli.calls)
        assert cli.served == ({running.port} if detail.startswith("already") else set())


def test_shutdown_removes_a_running_serve_entry_first() -> None:
    cli = FakeCli()
    with _serve(cli=cli) as running:
        httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert cli.served == {running.port}
    # The server's own shutdown removed it; release() has nothing left to do.
    assert cli.served == set()
    calls = len(cli.calls)
    running.remote.release()
    assert len(cli.calls) == calls


def test_release_removes_a_serve_entry_left_running() -> None:
    cli = FakeCli()
    remote = RemoteControl(8765, tailscale=Tailscale(cli))
    remote._served = True  # stop() could not remove it in time
    cli.served = {8765}
    remote.release()
    assert cli.served == set() and remote._active is None


def test_a_funneled_port_counts_as_taken() -> None:
    cli = FakeCli(
        serve_status=CliResult(0, '{"AllowFunnel": {"mac.tail1234.ts.net:8765": true}}')
    )
    problem = Tailscale(cli).serve(8765, "http://127.0.0.1:1")
    assert problem is not None and "funnels" in problem
    assert not any("--bg" in call for call in cli.calls)


def test_an_unrunnable_cli_is_a_reason_and_the_sheet_still_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from clauz3.approvals import tailscale

    broken = tmp_path / "tailscale"
    broken.write_bytes(b"\x7fELF not really")
    broken.chmod(0o755)
    monkeypatch.setattr(tailscale, "find_cli", lambda: str(broken))
    status = Tailscale().status()
    assert not status.ok and "could not run" in (status.reason or "")
    with _serve(cli=None) as running:
        running.remote.tailscale = Tailscale()
        sheet = httpx.get(
            f"{running.local}/api/remote?details=1",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert sheet.status_code == 200
        assert sheet.json()["availability"]["tailscale"]["ok"] is False


def test_unknown_route_is_refused(service: Service) -> None:
    response = httpx.post(
        f"{service.local}/api/remote/start?via=carrier-pigeon",
        headers={"Authorization": f"Bearer {DECIDE}"},
        trust_env=False,
    )
    assert response.status_code == 409


def test_the_launcher_shows_no_terminal_qr_through_tailscale(
    capfd: pytest.CaptureFixture[str],
) -> None:
    from clauz3.sessions.launcher import _start_remote

    with _serve(cli=FakeCli()) as running:
        _start_remote(running.local, DECIDE, show_qr=True, via="tailscale")
    err = capfd.readouterr().err
    assert f"on at https://{TAILNET}:{running.port}" in err
    assert "HTTPS through Tailscale" in err
    assert "Scan the QR code in the workspace's Remote control sheet." in err
    assert "#key=" not in err


def test_remote_tailscale_refuses_without_tailscale(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from clauz3.cli import main
    from clauz3.sessions import launcher

    monkeypatch.setattr(
        launcher, "Tailscale", lambda: Tailscale(FakeCli(installed=False))
    )
    assert main(["ui", "--tailscale", "--no-browser"]) == 2
    assert "--tailscale: Tailscale isn't installed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["ui"], None),
        (["ui", "--remote"], "lan"),
        (["ui", "--remote", "codex"], "lan"),
        (["ui", "--tailscale"], "tailscale"),
        (["ui", "--remote", "--tailscale"], "tailscale"),
    ],
)
def test_remote_route_arguments(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: str | None
) -> None:
    from clauz3 import cli
    from clauz3.sessions import launcher

    seen: dict[str, Any] = {}

    def fake_start(**kwargs: Any) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(launcher, "start_session", fake_start)
    assert cli.main(argv) == 0
    assert seen["remote"] == expected


# ── output from the tailscale CLI is not trusted to be well-formed ────────────


@pytest.mark.parametrize("stdout", ["null\n", "not json", "[1, 2]", '{"partial": '])
def test_unreadable_tailscale_status_is_a_reason(stdout: str) -> None:
    status = Tailscale(FakeCli(status_stdout=stdout)).status()
    assert not status.ok
    assert "can't read" in (status.reason or "")


@pytest.mark.parametrize(
    "serve_status",
    [
        pytest.param(CliResult(1, "", "permission denied"), id="fails"),
        pytest.param(CliResult(-1, '{"TCP": ', "timed out"), id="times-out"),
        pytest.param(CliResult(0, "garbage"), id="garbage"),
        pytest.param(CliResult(0, '{"TCP": [443]}'), id="odd-shape"),
    ],
)
def test_an_unreadable_serve_config_refuses_rather_than_overwrite(
    serve_status: CliResult,
) -> None:
    cli = FakeCli(serve_status=serve_status)
    with _serve(cli=cli) as running:
        response = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert response.status_code == 409
        assert (
            "Could not read Tailscale's serve configuration"
            in (response.json()["detail"])
        )
    assert not any("--bg" in call for call in cli.calls)


def test_a_null_serve_config_means_nothing_is_served() -> None:
    cli = FakeCli(serve_status=CliResult(0, "null\n"))
    with _serve(cli=cli) as running:
        started = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert started.status_code == 200
        assert cli.served == {running.port}
        running.manage("stop")


@pytest.mark.parametrize(
    "forwarded",
    [
        "<b>x;",
        "phone",
        "100.101.1.2, nonsense",
        "127.0.0.1",
        "::",
        "169.254.1.1",
        "8.8.8.8",
        "192.168.1.40",
    ],
)
def test_a_forwarded_address_must_be_an_address(forwarded: str) -> None:
    with _serve(cli=FakeCli()) as running:
        httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        with _through_tailscale(running, forwarded=forwarded) as forged:
            assert forged.get("/").status_code == 403


def test_rotating_the_forwarded_address_does_not_escape_the_throttle() -> None:
    with _serve(cli=FakeCli()) as running:
        started = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        ).json()
        origin = started["origin"]
        statuses = []
        for n in range(MAX_FAILURES + 1):
            with _through_tailscale(running, forwarded=f"100.101.1.{n + 10}") as c:
                statuses.append(
                    c.post(
                        "/ui/remote/session",
                        json={"key": "wrong"},
                        headers={"Origin": origin},
                    ).status_code
                )
        assert statuses == [401] * MAX_FAILURES + [429]
        running.manage("stop")


def test_the_proxy_headers_never_reach_the_app() -> None:
    from clauz3.approvals.remote import RemoteGate

    seen: list[dict[str, Any]] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope)

    remote = RemoteControl(8765)
    remote._active = type("A", (), {"generation": 1})()  # serves generation 1
    route = Route("tailscale", TAILNET, f"https://{TAILNET}:8765")
    gate = RemoteGate(app, remote, 1, route)
    scope = {
        "type": "http",
        "path": "/health",
        "client": ("127.0.0.1", 5000),
        "scheme": "http",
        "headers": [
            (b"host", f"{TAILNET}:8765".encode()),
            (b"x-forwarded-for", TAILNET_PHONE.encode()),
            (b"x-forwarded-proto", b"https"),
            (b"x-forwarded-host", TAILNET.encode()),
            (b"tailscale-user-login", b"someone@example.com"),
        ],
    }
    asyncio.run(gate(scope, None, None))  # type: ignore[arg-type]
    (passed,) = seen
    assert passed["client"] == (TAILNET_PHONE, 0) and passed["scheme"] == "https"
    assert {k for k, _ in passed["headers"]} == {b"host"}


# ── deciding and chatting through tailscale serve ─────────────────────────────


def _start_tailscale(running: Service) -> tuple[str, str]:
    """Start through Tailscale and sign a phone in: (origin, cookie)."""
    started = httpx.post(
        f"{running.local}/api/remote/start?via=tailscale",
        headers={"Authorization": f"Bearer {DECIDE}"},
        trust_env=False,
    ).json()
    origin = started["origin"]
    with _through_tailscale(running) as phone:
        signed = phone.post(
            "/ui/remote/session",
            json={"key": _key(started["share_url"])},
            headers={"Origin": origin},
        )
    return origin, signed.cookies[APPROVER_SESSION_COOKIE]


def test_a_phone_decides_through_tailscale() -> None:
    with _serve(cli=FakeCli()) as running:
        origin, cookie = _start_tailscale(running)
        threading.Thread(
            target=httpx.post,
            args=(f"{running.local}/requests",),
            kwargs={
                "json": {"program_sha256": "abc123"},
                "headers": {"Authorization": "Bearer submit-key"},
                "trust_env": False,
                "timeout": 30,
            },
            daemon=True,
        ).start()
        jar = {APPROVER_SESSION_COOKIE: cookie}
        with _through_tailscale(running, cookies=jar) as phone:
            for _ in range(200):
                if phone.get("/api/requests").json():
                    break
                time.sleep(0.02)
            decision = {"decision": "approved_once"}
            url = "/api/requests/clr_abc123/decision"
            plain = origin.replace("https://", "http://")
            for wrong in [
                plain,
                "https://evil.example",
                f"http://{LAN}:{running.port}",
            ]:
                refused = phone.post(url, json=decision, headers={"Origin": wrong})
                assert refused.status_code == 403, wrong
            accepted = phone.post(url, json=decision, headers={"Origin": origin})
            assert accepted.status_code == 200
            assert phone.get("/api/requests/clr_abc123").json()["status"] == "approved"


def _tailscale_socket(
    running: Service, origin: str, cookie: str | None
) -> websockets.sync.client.ClientConnection:
    headers = {"Origin": origin, "X-Forwarded-For": TAILNET_PHONE}
    if cookie is not None:
        headers["Cookie"] = f"{APPROVER_SESSION_COOKIE}={cookie}"
    return websockets.sync.client.connect(
        f"ws://{TAILNET}:{running.port}/api/chat/acp",
        sock=socket.create_connection(("127.0.0.1", running.lan_ports[-1])),
        additional_headers=headers,
        open_timeout=10,
    )


def test_a_phone_chat_socket_works_through_tailscale(
    tailscale_workspace: Service,
) -> None:
    origin, cookie = _start_tailscale(tailscale_workspace)
    with _tailscale_socket(tailscale_workspace, origin, cookie) as socket_:
        assert socket_.recv(timeout=10)
    plain = origin.replace("https://", "http://")
    for headers in [(plain, cookie), (origin, None)]:
        with (
            _tailscale_socket(tailscale_workspace, *headers) as refused,
            pytest.raises(ConnectionClosed),
        ):
            refused.recv(timeout=10)
        assert refused.close_code == 1008


def test_a_serve_status_error_reaches_the_refusal() -> None:
    cli = FakeCli(serve_status=CliResult(1, "", "Access denied: serve config denied"))
    problem = Tailscale(cli).serve(8765, "http://127.0.0.1:1")
    assert problem is not None and "Access denied: serve config denied" in problem


def test_a_failure_while_going_live_removes_the_serve_entry() -> None:
    cli = FakeCli()
    with _serve(cli=cli) as running:

        def broken() -> str:
            raise RuntimeError("no entropy")

        running.remote._credential_factory = broken
        response = httpx.post(
            f"{running.local}/api/remote/start?via=tailscale",
            headers={"Authorization": f"Bearer {DECIDE}"},
            trust_env=False,
        )
        assert response.status_code == 500
        assert cli.served == set()
        assert running.remote.snapshot(manage=True)["state"] != "running"


def test_tailscale_status_is_reused_briefly() -> None:
    cli = FakeCli()
    now = [0.0]
    remote = RemoteControl(
        8765,
        host_resolver=lambda: None,
        interfaces=lambda: [],
        tailscale=Tailscale(cli),
        clock=lambda: now[0],
    )
    for _ in range(3):
        remote.availability()
    assert cli.calls.count(["status", "--json"]) == 1
    now[0] = 6.0
    remote.availability()
    assert cli.calls.count(["status", "--json"]) == 2


def test_the_running_status_names_the_interface(service: Service) -> None:
    started = service.manage("start").json()
    assert started["interface"] == "en0"


def test_a_phone_cannot_get_a_sign_in_ticket(service: Service) -> None:
    key = _key(service.manage("start").json()["share_url"])
    cookie = _sign_in(service, key).cookies[APPROVER_SESSION_COOKIE]
    with service.lan(cookies={APPROVER_SESSION_COOKIE: cookie}) as phone:
        response = phone.post(
            "/api/login-ticket",
            headers={
                "Origin": f"http://{LAN}:{service.port}",
                "Authorization": f"Bearer {DECIDE}",
            },
        )
    assert response.status_code == 403
