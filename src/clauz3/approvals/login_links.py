"""Deliver a running server's approver sign-in link only to the approver.

The link carries the approver (decision) key, so whoever reads it can approve
any program. Terminal output is not private: other agents can read a terminal
(``orca terminal read``), and so can tmux scrollback, CI logs and screen
sharing. Servers therefore never print the key. They deliver it in one of
three ways:

- by opening the browser directly;
- by a per-port copy kept here, in a 0700 directory as a 0600 file, for
  ``clauz3 login-url`` to open in the browser, or to print only to a terminal;
- by :func:`hand_off_key`, which writes it to a file descriptor inherited from
  a trusted parent process such as an IDE (``--approver-key-fd``).

Processes running as the same OS user can read the saved copy, just as they
can read the rest of the user's files; run untrusted agents as another user
when that matters. Nothing else reads or prints these files.

>>> url = "http://127.0.0.1:8765/ui/login?key=secret"
>>> _port(url)
8765
>>> _port(http_origin("::1", 8765) + "/ui/login?key=secret")
8765
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from clauz3.libraries.discovery import global_library_root

#: Cookie carrying an approver browser session, local (minted by
#: ``/ui/login``) or remote (minted by remote control's credential exchange).
APPROVER_SESSION_COOKIE = "clauz3_approver_session"


class LoginLinkError(Exception):
    """No running clauz3 server has a saved sign-in link."""


def http_origin(host: str, port: int) -> str:
    """The ``http://`` origin for a bind host, bracketing an IPv6 address.

    >>> http_origin("127.0.0.1", 8765)
    'http://127.0.0.1:8765'
    >>> http_origin("::1", 8765)
    'http://[::1]:8765'
    """
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def check_handoff_fd(fd: int) -> None:
    """Refuse a key handoff descriptor that could put the key on a terminal.

    The descriptor must be open for writing, and must be neither standard
    input, output or error nor a terminal.

    >>> check_handoff_fd(1)
    Traceback (most recent call last):
    ...
    ValueError: --approver-key-fd must not be standard input, output or error
    >>> read, write = os.pipe()
    >>> check_handoff_fd(read)
    Traceback (most recent call last):
    ...
    ValueError: --approver-key-fd must be open for writing
    >>> check_handoff_fd(write)
    >>> os.close(read); os.close(write)
    """
    if fd in (0, 1, 2):
        raise ValueError(
            "--approver-key-fd must not be standard input, output or error"
        )
    import fcntl  # POSIX only; keep `import clauz3.cli` working elsewhere.

    try:
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    except OSError as exc:
        raise ValueError(f"--approver-key-fd {fd} is not an open descriptor") from exc
    if os.isatty(fd):
        raise ValueError("--approver-key-fd must not be a terminal")
    if flags & os.O_ACCMODE == os.O_RDONLY:
        raise ValueError("--approver-key-fd must be open for writing")


def hand_off_key(
    fd: int, origin: str, key: str, extra: dict[str, object] | None = None
) -> None:
    """Write the approver key to a trusted parent's descriptor, then close it.

    One JSON line: ``{"origin": ..., "key": ..., "login_url": ...}``, plus
    ``extra`` (an embedded session's spec) when given. The parent reads to
    end of file.

    >>> read, write = os.pipe()
    >>> hand_off_key(write, "http://127.0.0.1:8765", "secret")
    >>> with os.fdopen(read) as stream:
    ...     json.loads(stream.read())["login_url"]
    'http://127.0.0.1:8765/ui/login?key=secret'
    """
    check_handoff_fd(fd)
    record = {
        **(extra or {}),
        "origin": origin,
        "key": key,
        "login_url": f"{origin}/ui/login?key={key}",
    }
    with os.fdopen(fd, "w") as stream:
        stream.write(json.dumps(record) + "\n")


def open_in_browser(url: str) -> bool:
    """Open a sign-in link in the desktop's browser; whether one was started.

    The opener's command line is visible to other processes (``ps``), so a
    ``/ui/login?key=…`` link is never put there. The running server is asked
    for a one-time ticket (:func:`ticket_link`) and the browser opens
    ``/ui/login?ticket=…``: one sign-in, valid for a minute. If no ticket can
    be had, nothing is opened and this returns ``False``.

    Python's ``webbrowser`` would let the opener write to this terminal (as
    ``xdg-open`` does when no browser is configured, quoting the URL) and
    falls back to console browsers that show it on screen. This uses only the
    desktop opener (``open`` on macOS, ``xdg-open`` under a graphical session
    elsewhere) with its standard streams discarded.
    """
    command = browser_command(url, sys.platform, os.environ)
    if command is None or shutil.which(command[0]) is None:
        return False
    if _key(url):
        ticket = ticket_link(url)
        if ticket is None:
            return False
        command = [*command[:-1], ticket]
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


def ticket_link(url: str) -> str | None:
    """A one-time ``/ui/login?ticket=…`` link for the server ``url`` names.

    Asks the server, on loopback with the approver key as a bearer; the key
    travels only in that request's header. ``None`` if the server is
    unreachable or refuses (an old server, say). Never raises for that, and
    never returns the key.
    """
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    request = Request(
        f"{origin}/api/login-ticket",
        method="POST",
        headers={
            "Authorization": f"Bearer {_key(url)}",
            # As in _serving: the allow-list always has 127.0.0.1, and its
            # host check cannot parse a bracketed IPv6 Host header.
            "Host": f"127.0.0.1:{_port(url)}",
        },
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
            payload = json.loads(response.read(4096))
    except (OSError, ValueError):  # unreachable, refused, or not JSON
        return None
    ticket = payload.get("ticket") if isinstance(payload, dict) else None
    return f"{origin}/ui/login?ticket={ticket}" if isinstance(ticket, str) else None


def _key(url: str) -> str:
    """The ``key`` query parameter of a sign-in link, or ``""``.

    >>> _key("http://127.0.0.1:8765/ui/login?key=secret"), _key("http://h/ui")
    ('secret', '')
    """
    return parse_qs(urlsplit(url).query).get("key", [""])[0]


def can_open_browser() -> bool:
    """Whether this session has a desktop browser opener to hand links to."""
    command = browser_command("http://127.0.0.1/", sys.platform, os.environ)
    return command is not None and shutil.which(command[0]) is not None


def browser_command(
    url: str, platform: str, environ: Mapping[str, str]
) -> list[str] | None:
    """The desktop opener command for ``url``, or ``None`` without a desktop.

    >>> browser_command("http://h/", "darwin", {})
    ['open', 'http://h/']
    >>> browser_command("http://h/", "linux", {"DISPLAY": ":0"})
    ['xdg-open', 'http://h/']
    >>> browser_command("http://h/", "linux", {"TERM": "xterm"}) is None
    True
    """
    if platform == "darwin":
        return ["open", url]
    if environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"):
        return ["xdg-open", url]
    return None


def keep_link(url: str) -> bool:
    """Save ``url`` if the user store allows it; otherwise warn and go on.

    A read-only or broken store must not stop the server, which may still open
    the browser itself. The warning never includes the link.
    """
    try:
        save_login_url(url)
    except (OSError, ValueError) as exc:
        _warn("save", exc)
        return False
    return True


def forget_link(url: str) -> None:
    """Remove a link saved by :func:`keep_link`, warning if that fails."""
    try:
        remove_login_url(url)
    except (OSError, ValueError) as exc:
        _warn("remove", exc)


def login_links_dir() -> Path:
    """The user-only directory holding one ``<port>.url`` file per server."""
    return global_library_root() / "login"


def save_login_url(url: str) -> Path:
    """Write ``url`` for its port, replacing any link from an earlier start."""
    directory = _directory()
    path = directory / f"{_port(url)}.url"
    # Write a fresh 0600 file then rename it, so a reader never sees a partial
    # link and an existing file's permissions cannot leak into the new one.
    temporary = directory / f".{path.name}.{secrets.token_hex(8)}"
    descriptor = os.open(
        temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(descriptor, "w") as stream:
        stream.write(url + "\n")
    os.replace(temporary, path)
    return path


def remove_login_url(url: str) -> None:
    """Remove the saved link unless a newer server on the port replaced it."""
    path = login_links_dir() / f"{_port(url)}.url"
    if _read(path) == url:
        # Another server stopping at the same moment may already have removed it.
        with suppress(FileNotFoundError):
            path.unlink()


def login_url(port: int | None = None) -> str:
    """The sign-in link for the server on ``port``, or the newest running one."""
    directory = login_links_dir()
    if port is not None:
        path = directory / f"{port}.url"
        url = _read(path)
        if url is None:
            raise LoginLinkError(
                f"no clauz3 server sign-in link is saved for port {port}; "
                "start one with `clauz3 ui`"
            )
        if not _serving(url):
            raise LoginLinkError(
                f"the clauz3 server on port {port} is not running; "
                "start it again with `clauz3 ui`"
            )
        return url
    paths = sorted(
        directory.glob("*.url") if directory.is_dir() else [],
        key=lambda p: p.lstat().st_mtime,
        reverse=True,
    )
    for path in paths:
        url = _read(path)
        if url is not None and _serving(url):
            return url
    raise LoginLinkError("no clauz3 server is running; start one with `clauz3 ui`")


def _directory() -> Path:
    directory = login_links_dir()
    if directory.is_symlink():
        raise ValueError("login link directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # ``mkdir`` leaves an existing directory's mode alone; keep it user-only.
    directory.chmod(0o700)
    return directory


def _read(path: Path) -> str | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor) as stream:
        return stream.read(4097).strip() or None


def _port(url: str) -> int:
    port = urlsplit(url).port
    if port is None:
        raise ValueError("a sign-in link must name its port")
    return port


def _serving(url: str) -> bool:
    """Whether a clauz3 server answers the link's unauthenticated health check.

    The request goes to ``/health`` only and carries no key. A port now used by
    another program, or a silent one, does not count as a running server.
    """
    parts = urlsplit(url)
    request = Request(
        f"{parts.scheme}://{parts.netloc}/health",
        # The service's host allow-list always includes 127.0.0.1, and its
        # host check cannot parse a bracketed IPv6 Host header.
        headers={"Host": f"127.0.0.1:{_port(url)}"},
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=1) as response:
            body = response.read(256)
    except OSError:
        return False
    try:
        return bool(json.loads(body) == {"ok": True})
    except ValueError:
        return False


def _warn(action: str, exc: OSError | ValueError) -> None:
    # ``exc`` describes a store path or a malformed port, never the key.
    print(
        f"warning: could not {action} the sign-in link for `clauz3 login-url`: {exc}",
        file=sys.stderr,
    )
