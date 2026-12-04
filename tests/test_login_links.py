"""Private sign-in link files and the ``clauz3 login-url`` command."""

import json
import os
import socket
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from clauz3.approvals.login_links import (
    LoginLinkError,
    login_links_dir,
    login_url,
    remove_login_url,
    save_login_url,
)
from clauz3.approvals.service import serve_approval_service
from clauz3.cli import main


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@contextmanager
def http_server(body: bytes) -> Iterator[int]:
    """A local HTTP server answering every GET with ``body``."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield int(httpd.server_address[1])
        httpd.shutdown()


@pytest.fixture
def server() -> Iterator[int]:
    """A port answering ``GET /health`` like a running clauz3 server."""
    with http_server(json.dumps({"ok": True}).encode()) as port:
        yield port


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def link(port: int, key: str = "first") -> str:
    return f"http://127.0.0.1:{port}/ui/login?key={key}"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_saved_link_is_private_to_the_user(home: Path, server: int) -> None:
    path = save_login_url(link(server))
    assert path == home / "login" / f"{server}.url"
    assert path.read_text() == link(server) + "\n"
    assert mode(path) == 0o600
    assert mode(path.parent) == 0o700


def test_existing_directory_is_made_private(server: int) -> None:
    login_links_dir().mkdir(parents=True, mode=0o755)
    login_links_dir().chmod(0o755)
    save_login_url(link(server))
    assert mode(login_links_dir()) == 0o700


def test_restart_replaces_the_link(server: int) -> None:
    path = save_login_url(link(server, "first"))
    path.chmod(0o644)  # A replaced file never keeps an old file's mode.
    assert save_login_url(link(server, "second")) == path
    assert path.read_text() == link(server, "second") + "\n"
    assert mode(path) == 0o600
    assert login_url(server) == link(server, "second")
    assert sorted(p.name for p in login_links_dir().iterdir()) == [path.name]


def test_stopping_an_old_server_keeps_the_new_link(server: int) -> None:
    save_login_url(link(server, "first"))
    path = save_login_url(link(server, "second"))
    remove_login_url(link(server, "first"))
    assert path.exists()
    remove_login_url(link(server, "second"))
    assert not path.exists()
    remove_login_url(link(server, "second"))  # Already gone is fine.


def test_symlinked_directory_is_refused(home: Path, tmp_path: Path) -> None:
    home.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (home / "login").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="symlink"):
        save_login_url(link(8765))


def test_default_is_the_newest_running_server(server: int) -> None:
    stopped = free_port()
    save_login_url(link(server, "running"))
    older = time.time() - 60
    os.utime(login_links_dir() / f"{server}.url", (older, older))
    # A newer file left by a server that crashed is skipped.
    save_login_url(link(stopped, "crashed"))
    assert login_url() == link(server, "running")
    with http_server(json.dumps({"ok": True}).encode()) as port:
        save_login_url(link(port, "newest"))
        assert login_url() == link(port, "newest")


def test_missing_and_stale_links_are_explained() -> None:
    with pytest.raises(LoginLinkError, match="no clauz3 server is running"):
        login_url()
    with pytest.raises(LoginLinkError, match="no clauz3 server sign-in link is saved"):
        login_url(8765)
    port = free_port()
    save_login_url(link(port))
    with pytest.raises(LoginLinkError, match=f"on port {port} is not running"):
        login_url(port)
    with pytest.raises(LoginLinkError, match="no clauz3 server is running"):
        login_url()


def test_a_port_reused_by_another_program_is_not_running(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with http_server(b"<html>someone else</html>") as port:
        save_login_url(link(port))
        with pytest.raises(LoginLinkError, match=f"on port {port} is not running"):
            login_url(port)
        with pytest.raises(LoginLinkError, match="no clauz3 server is running"):
            login_url()
    with socket.socket() as silent:
        # A bare TCP listener that never answers HTTP is not a clauz3 server.
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        port = silent.getsockname()[1]
        save_login_url(link(port))
        with pytest.raises(LoginLinkError, match="is not running"):
            login_url(port)


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """URLs the CLI opened in a (fake) browser."""
    opened: list[str] = []

    def open_url(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr("clauz3.approvals.login_links.open_in_browser", open_url)
    monkeypatch.setattr("clauz3.approvals.login_links.can_open_browser", lambda: True)
    return opened


def terminal(monkeypatch: pytest.MonkeyPatch, isatty: bool) -> None:
    import sys

    monkeypatch.setattr(sys.stdout, "isatty", lambda: isatty)


def test_cli_opens_the_link_without_printing_it(
    server: int, browser: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    save_login_url(link(server))
    assert main(["login-url"]) == 0
    assert browser == [link(server)]
    captured = capsys.readouterr()
    assert "key=" not in captured.out + captured.err


def test_cli_reports_a_missing_browser(
    server: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    save_login_url(link(server))
    monkeypatch.setattr("clauz3.approvals.login_links.can_open_browser", lambda: False)
    assert main(["login-url"]) == 2
    captured = capsys.readouterr()
    assert "login-url --print" in captured.err
    assert "key=" not in captured.out + captured.err


def test_cli_names_a_server_that_issued_no_ticket(
    server: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    save_login_url(link(server))
    monkeypatch.setattr("clauz3.approvals.login_links.can_open_browser", lambda: True)
    monkeypatch.setattr(
        "clauz3.approvals.login_links.open_in_browser", lambda url: False
    )
    assert main(["login-url"]) == 2
    captured = capsys.readouterr()
    assert f"server on port {server} did not issue" in captured.err
    assert "--print" not in captured.err
    assert "key=" not in captured.out + captured.err


def test_cli_prints_the_link_only_to_a_terminal(
    server: int,
    browser: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_login_url(link(server))
    terminal(monkeypatch, True)
    assert main(["login-url", "--print"]) == 0
    assert capsys.readouterr().out == link(server) + "\n"
    terminal(monkeypatch, False)
    assert main(["login-url", "--print"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "standard output is not a terminal" in captured.err
    assert "key=" not in captured.err
    assert browser == []


def test_cli_print_refuses_a_pipe(server: int) -> None:
    """Run as an agent's shell tool would: stdout captured by a pipe."""
    import subprocess
    import sys

    save_login_url(link(server))
    result = subprocess.run(
        [sys.executable, "-m", "clauz3", "login-url", "--print"],
        capture_output=True,
        text=True,
        env={**os.environ},
        timeout=60,
    )
    assert result.returncode == 2
    assert "standard output is not a terminal" in result.stderr
    assert "key=" not in result.stdout + result.stderr


@contextmanager
def real_service(host: str = "127.0.0.1") -> Iterator[int]:
    """A real approval service on ``host`` whose approver key is ``secret``."""
    import uvicorn

    from clauz3.approvals.service import create_approval_app

    app = create_approval_app(
        auth_token="submit",
        decision_token="secret",
        allowed_hosts=sorted({host, "127.0.0.1", "localhost", "::1"}),
    )
    listener = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    listener.bind((host, 0))
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        while not server.started:
            time.sleep(0.01)
        yield int(listener.getsockname()[1])
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()


@pytest.fixture
def service() -> Iterator[int]:
    with real_service() as port:
        yield port


def test_browser_opener_cannot_write_to_the_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    service: int,
) -> None:
    """Openers such as xdg-open quote the URL in their errors; discard them."""
    import sys

    from clauz3.approvals.login_links import open_in_browser

    seen = tmp_path / "seen"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("open", "xdg-open"):
        opener = bin_dir / name
        opener.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "print('opening', sys.argv[1])\n"
            "print('no method available for', sys.argv[1], file=sys.stderr)\n"
            f"open({str(seen)!r}, 'w').write(sys.argv[1])\n"
        )
        opener.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0")
    assert open_in_browser(link(service, "secret")) is True
    deadline = time.monotonic() + 30
    while not (seen.exists() and seen.read_text()):
        assert time.monotonic() < deadline, "opener did not run"
        time.sleep(0.05)
    # The opener's argv (visible to ps) holds a one-time ticket, not the key.
    opened = seen.read_text()
    assert opened.startswith(f"http://127.0.0.1:{service}/ui/login?ticket=")
    assert "secret" not in opened
    captured = capfd.readouterr()
    assert "secret" not in captured.out + captured.err
    # The ticket signs in once.
    first = httpx.get(opened, follow_redirects=False, trust_env=False)
    assert first.status_code == 303
    assert "clauz3_approver_session" in first.headers["set-cookie"]
    again = httpx.get(opened, follow_redirects=False, trust_env=False)
    assert again.status_code == 401


def test_no_ticket_means_no_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the server cannot issue a ticket, nothing is opened: never the key."""
    import sys

    from clauz3.approvals.login_links import open_in_browser

    seen = tmp_path / "seen"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("open", "xdg-open"):
        opener = bin_dir / name
        opener.write_text(
            f"#!{sys.executable}\nimport sys\nopen({str(seen)!r}, 'w').write('ran')\n"
        )
        opener.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0")
    assert open_in_browser(link(free_port(), "secret")) is False
    time.sleep(0.2)
    assert not seen.exists()


def test_tickets_need_the_key_and_loopback_and_expire(
    service: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.approvals import service as service_module

    url = f"http://127.0.0.1:{service}/api/login-ticket"
    assert httpx.post(url, trust_env=False).status_code == 401
    wrong = {"Authorization": "Bearer submit"}
    assert httpx.post(url, headers=wrong, trust_env=False).status_code == 401
    right = {"Authorization": "Bearer secret"}
    monkeypatch.setattr(service_module, "LOGIN_TICKET_SECONDS", -1.0)
    ticket = httpx.post(url, headers=right, trust_env=False).json()["ticket"]
    expired = httpx.get(
        f"http://127.0.0.1:{service}/ui/login?ticket={ticket}",
        follow_redirects=False,
        trust_env=False,
    )
    assert expired.status_code == 401


def test_no_desktop_means_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a desktop, never fall back to a console browser on the TTY."""
    import sys

    from clauz3.approvals import login_links

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert login_links.open_in_browser(link(8765, "secret")) is False


def test_cli_honours_port(
    server: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = free_port()
    save_login_url(link(server, "chosen"))
    save_login_url(link(other, "other"))
    terminal(monkeypatch, True)
    assert main(["login-url", "--print", "--port", str(server)]) == 0
    assert capsys.readouterr().out == link(server, "chosen") + "\n"
    assert main(["login-url", "--print", "--port", str(other)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"error: the clauz3 server on port {other} is not running" in captured.err
    assert "key=" not in captured.err


def test_cli_errors_without_a_server(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["login-url"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: no clauz3 server is running; start one with `clauz3 ui`\n"
    )


def test_cli_only_reads(server: int, browser: list[str]) -> None:
    path = save_login_url(link(server))
    before = path.stat()
    assert main(["login-url"]) == 0
    after = path.stat()
    assert (after.st_mtime_ns, after.st_mode) == (before.st_mtime_ns, before.st_mode)


def fake_serve(monkeypatch: pytest.MonkeyPatch, during: Any) -> list[int]:
    """Replace uvicorn's serving loop; record the port of each bound socket."""
    ports: list[int] = []

    def run(self: uvicorn.Server, sockets: list[socket.socket]) -> None:
        [listener] = sockets
        ports.append(listener.getsockname()[1])
        during(ports[-1])

    monkeypatch.setattr(uvicorn.Server, "run", run)
    return ports


def test_approval_service_saves_its_link_while_serving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []
    ports = fake_serve(monkeypatch, lambda port: seen.append(_saved(port)))
    serve_approval_service(
        host="127.0.0.1", port=0, auth_token="submit", decision_token="decide"
    )
    [port] = ports
    assert seen == [link(port, "decide")]
    assert not (login_links_dir() / f"{port}.url").exists()
    captured = capsys.readouterr()
    assert "clauz3 login-url" in captured.out
    assert "decide" not in captured.out + captured.err


def test_approval_service_hands_the_key_to_the_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read, write = os.pipe()
    ports = fake_serve(monkeypatch, lambda port: None)
    serve_approval_service(
        host="127.0.0.1",
        port=0,
        auth_token="submit",
        decision_token="decide",
        approver_key_fd=write,
    )
    with os.fdopen(read) as stream:
        handed = json.loads(stream.read())
    [port] = ports
    assert handed == {
        "origin": f"http://127.0.0.1:{port}",
        "key": "decide",
        "login_url": link(port, "decide"),
    }
    # The host owns delivery: no copy is kept on disk.
    assert not login_links_dir().exists()
    captured = capsys.readouterr()
    assert "decide" not in captured.out + captured.err
    assert "handed to the host process" in captured.out


def test_approval_service_logs_no_request_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs: list[uvicorn.Config] = []

    def run(self: uvicorn.Server, sockets: list[socket.socket]) -> None:
        configs.append(self.config)

    monkeypatch.setattr(uvicorn.Server, "run", run)
    serve_approval_service(
        host="127.0.0.1", port=0, auth_token="submit", decision_token="decide"
    )
    # An access log would record each GET /ui/login?key=<token>.
    assert [config.access_log for config in configs] == [False]


def test_handoff_needs_an_approver_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read, write = os.pipe()
    ports = fake_serve(monkeypatch, lambda port: None)
    args = ["approval-service", "--port", "0", "--no-auth", "--approver-key-fd"]
    assert main([*args, str(write)]) == 2
    os.close(read)
    os.close(write)
    assert ports == []
    assert "--no-auth" in capsys.readouterr().err


@pytest.mark.parametrize("fd", ["0", "1", "2", "999"])
def test_cli_refuses_an_unsafe_key_fd(
    fd: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ports = fake_serve(monkeypatch, lambda port: None)
    assert main(["approval-service", "--port", "0", "--approver-key-fd", fd]) == 2
    assert ports == []
    captured = capsys.readouterr()
    assert captured.err.startswith("error: --approver-key-fd ")
    assert "key=" not in captured.out + captured.err


def test_a_busy_port_leaves_the_running_servers_link(
    server: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = save_login_url(link(server, "running"))
    before = path.read_bytes()
    ports = fake_serve(monkeypatch, lambda port: None)
    with pytest.raises(OSError):
        serve_approval_service(
            host="127.0.0.1", port=server, auth_token="submit", decision_token="other"
        )
    assert ports == []
    assert path.read_bytes() == before
    assert login_url(server) == link(server, "running")
    assert "key=other" not in capsys.readouterr().out


def test_cli_reports_a_busy_port(
    server: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = save_login_url(link(server, "running"))
    before = path.read_bytes()
    fake_serve(monkeypatch, lambda port: None)
    assert main(["approval-service", "--port", str(server)]) == 2
    assert path.read_bytes() == before
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert "key=" not in captured.out + captured.err


@pytest.mark.parametrize("store", ["file", "read-only"])
def test_unwritable_store_only_warns(
    store: str,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if store == "file":
        home.write_text("not a directory")
    else:
        home.mkdir()
        home.chmod(0o500)
    served: list[int] = []
    ports = fake_serve(monkeypatch, served.append)
    try:
        serve_approval_service(
            host="127.0.0.1", port=0, auth_token="submit", decision_token="decide"
        )
    finally:
        if store == "read-only":
            home.chmod(0o700)
    assert served == ports and len(ports) == 1
    captured = capsys.readouterr()
    # The key is never printed, even when it could not be saved.
    assert "decide" not in captured.out
    [warning] = captured.err.splitlines()
    assert warning.startswith("warning: could not save the sign-in link")
    assert "key=" not in warning


def test_unwritable_store_refuses_a_generated_token(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nobody could ever learn a generated token that was not saved."""
    home.write_text("not a directory")
    ports = fake_serve(monkeypatch, lambda port: None)
    monkeypatch.delenv("CLAUZ3_APPROVAL_DECISION_TOKEN", raising=False)
    assert main(["approval-service", "--port", "0"]) == 2
    assert ports == []
    captured = capsys.readouterr()
    assert "error: could not save the approver sign-in link" in captured.err
    assert "key=" not in captured.out + captured.err


def test_keeping_and_forgetting_links_only_warn(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from clauz3.approvals.login_links import forget_link, keep_link

    assert keep_link(link(8765, "decide")) is True
    login_links_dir().chmod(0o500)
    try:
        forget_link(link(8765, "decide"))
    finally:
        login_links_dir().chmod(0o700)
    assert (login_links_dir() / "8765.url").exists()
    (login_links_dir() / "8765.url").unlink()
    login_links_dir().rmdir()
    home.rmdir()
    home.write_text("not a directory")
    assert keep_link(link(8765, "decide")) is False
    warnings = capsys.readouterr().err.splitlines()
    assert [w.split(":")[0] for w in warnings] == ["warning", "warning"]
    assert warnings[0].startswith("warning: could not remove the sign-in link")
    assert warnings[1].startswith("warning: could not save the sign-in link")
    assert not any("key=" in w for w in warnings)


def _ipv6_available() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6_available(), reason="no IPv6 loopback")
def test_ipv6_host_saves_a_bracketed_link(
    monkeypatch: pytest.MonkeyPatch, browser: list[str]
) -> None:
    servers: list[uvicorn.Server] = []
    original = uvicorn.Server.run

    def run(self: uvicorn.Server, sockets: list[socket.socket]) -> None:
        servers.append(self)
        original(self, sockets=sockets)

    monkeypatch.setattr(uvicorn.Server, "run", run)
    service = threading.Thread(
        target=serve_approval_service,
        kwargs={
            "host": "::1",
            "port": 0,
            "auth_token": "submit",
            "decision_token": "decide",
        },
    )
    service.start()
    try:
        deadline = time.monotonic() + 10
        while not (servers and servers[0].started):
            assert time.monotonic() < deadline, "service did not start"
            time.sleep(0.02)
        [path] = login_links_dir().glob("*.url")
        port = int(path.stem)
        expected = f"http://[::1]:{port}/ui/login?key=decide"
        assert path.read_text() == expected + "\n"
        assert main(["login-url", "--port", str(port)]) == 0
        assert browser == [expected]
    finally:
        if servers:
            servers[0].should_exit = True
        service.join(timeout=10)
    assert not service.is_alive()
    assert list(login_links_dir().glob("*.url")) == []


def _saved(port: int) -> str:
    path = login_links_dir() / f"{port}.url"
    assert mode(path) == 0o600
    return path.read_text().strip()


def test_an_ipv6_loopback_server_issues_tickets() -> None:
    from clauz3.approvals.login_links import http_origin, ticket_link

    with real_service("::1") as port:
        ticket = ticket_link(http_origin("::1", port) + "/ui/login?key=secret")
    assert ticket is not None
    assert ticket.startswith(f"http://[::1]:{port}/ui/login?ticket=")


@pytest.mark.parametrize(
    ("server", "client", "status"),
    [
        ("10.0.0.5", "10.0.0.5", 200),  # this computer, on its bound address
        ("10.0.0.5", "10.0.0.9", 403),  # another machine
    ],
)
def test_tickets_are_issued_to_this_computer_only(
    server: str, client: str, status: int
) -> None:
    from fastapi.testclient import TestClient

    from clauz3.approvals.service import create_approval_app

    app = create_approval_app(
        auth_token="submit",
        decision_token="secret",
        allowed_hosts=["127.0.0.1", server],
    )
    response = TestClient(
        app, base_url=f"http://{server}:8765", client=(client, 50000)
    ).post("/api/login-ticket", headers={"Authorization": "Bearer secret"})
    assert response.status_code == status
