"""Tailscale, read-only unless remote control is running through it.

clauz3 never installs Tailscale or changes its settings. It reads
``tailscale status --json`` to learn whether the CLI is installed and logged
in, and what this computer's MagicDNS name is. Only when remote control is
started through Tailscale does it add one ``tailscale serve`` entry, an HTTPS
listener on the workspace's own port number, and it removes that entry again
on stop. It refuses to start if that port is already served, so it never
replaces an entry it did not make.

>>> fake = FakeCli(status={"BackendState": "Running",
...                        "Self": {"DNSName": "mac.tail1234.ts.net."}})
>>> Tailscale(fake).status()
TailscaleStatus(installed=True, name='mac.tail1234.ts.net', reason=None)
>>> Tailscale(FakeCli(installed=False)).status().reason
"Tailscale isn't installed on this computer."
>>> for line in commands(8765, "mac.tail1234.ts.net"):
...     print(line)
tailscale serve --bg 8765
clauz3 ui --port 8765 --allowed-host mac.tail1234.ts.net
"""

import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Where the macOS app keeps its CLI when it is not on ``PATH``.
MACOS_APP_CLI = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")

NOT_INSTALLED = "Tailscale isn't installed on this computer."

#: Seconds to wait for ``tailscale status``; the sheet must not hang on it.
STATUS_TIMEOUT = 3.0
#: ``tailscale serve`` can wait for an admin to enable Serve or HTTPS.
SERVE_TIMEOUT = 15.0


@dataclass(frozen=True)
class CliResult:
    """What a ``tailscale`` invocation returned."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


#: Runs ``tailscale`` with these arguments; ``None`` when it isn't installed.
Runner = Callable[[Sequence[str], float], CliResult | None]


def find_cli() -> str | None:
    """The ``tailscale`` CLI on ``PATH``, else the macOS app's copy."""
    found = shutil.which("tailscale")
    if found is None and MACOS_APP_CLI.is_file():
        return str(MACOS_APP_CLI)
    return found


def run_cli(args: Sequence[str], timeout: float) -> CliResult | None:
    """Run the real CLI; a timeout is reported, not raised."""
    cli = find_cli()
    if cli is None:
        return None
    try:
        done = subprocess.run(
            [cli, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout.decode() if isinstance(exc.stdout, bytes) else exc.stdout
        return CliResult(-1, partial or "", f"timed out after {timeout:g} seconds")
    except OSError as exc:  # found but not runnable: wrong arch, bad shebang
        return CliResult(-1, "", f"could not run {cli}: {exc}")
    return CliResult(done.returncode, done.stdout, done.stderr)


@dataclass(frozen=True)
class TailscaleStatus:
    """Whether remote control can go through Tailscale, and as what name."""

    installed: bool
    name: str | None = None
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.name is not None


def json_object(text: str) -> dict[str, Any] | None:
    """``text`` as a JSON object; ``{}`` for ``null``, else ``None``.

    The CLI's output is outside clauz3's control: a partial line after a
    timeout, a warning, or ``null`` for a node that never had a serve config.

    >>> json_object('{"TCP": {}}'), json_object("null"), json_object("oops")
    ({'TCP': {}}, {}, None)
    >>> json_object("[1]") is None
    True
    """
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if value is None:
        return {}
    return value if isinstance(value, dict) else None


def commands(port: int, name: str) -> list[str]:
    """The manual route: serve the loopback port and allow its name."""
    return [
        f"tailscale serve --bg {port}",
        f"clauz3 ui --port {port} --allowed-host {name}",
    ]


class Tailscale:
    """The ``tailscale`` CLI, through an injectable runner."""

    def __init__(self, run: Runner = run_cli) -> None:
        self._run = run

    def status(self) -> TailscaleStatus:
        """Installed and logged in, with MagicDNS? Never changes anything."""
        result = self._run(["status", "--json"], STATUS_TIMEOUT)
        if result is None:
            return TailscaleStatus(False, reason=NOT_INSTALLED)
        if result.returncode != 0 and not result.stdout.strip():
            detail = (result.stderr.strip() or f"exit {result.returncode}").splitlines()
            return TailscaleStatus(True, reason=f"tailscale status failed: {detail[0]}")
        status = json_object(result.stdout)
        if not status:
            return TailscaleStatus(
                True, reason="tailscale status --json gave output clauz3 can't read."
            )
        state = status.get("BackendState")
        if state != "Running":
            return TailscaleStatus(
                True,
                reason=f"Tailscale is installed but not connected ({state}); "
                "run `tailscale up` or log in from its menu.",
            )
        me = status.get("Self")
        name = me.get("DNSName") if isinstance(me, dict) else None
        name = name.rstrip(".") if isinstance(name, str) else ""
        if not name:
            return TailscaleStatus(
                True, reason="Turn on MagicDNS for your tailnet to use Tailscale."
            )
        return TailscaleStatus(True, name)

    def served_ports(self) -> set[int] | str:
        """The ports ``tailscale serve`` already listens on, or why unknown."""
        result = self._run(["serve", "status", "--json"], STATUS_TIMEOUT)
        if result is None:
            return NOT_INSTALLED
        if result.returncode != 0:
            said = " ".join(result.stderr.split()) or f"exit {result.returncode}"
            return said
        config = json_object(result.stdout or "null")
        tcp = config.get("TCP") if config is not None else None
        funnel = config.get("AllowFunnel") if config is not None else None
        if (
            config is None
            or not isinstance(tcp, dict | None)
            or not isinstance(funnel, dict | None)
        ):
            return "unexpected output"
        # A Funnel grant for a port makes it public: count it as taken too.
        funneled = {str(key).rpartition(":")[2] for key in funnel or {}}
        return {int(port) for port in {*(tcp or {}), *funneled} if str(port).isdigit()}

    def serve(self, port: int, target: str) -> str | None:
        """Serve HTTPS on ``port`` to ``target``; an error message on failure.

        Refuses when the current serve configuration can't be read: the
        entry would replace one on that port that clauz3 did not make.
        """
        served = self.served_ports()
        if isinstance(served, str):
            return (
                "Could not read Tailscale's serve configuration "
                f"(tailscale serve status --json: {served}), so clauz3 won't add "
                "an entry."
            )
        if port in served:
            return (
                f"Tailscale already serves (or funnels) port {port}. Remove that "
                "entry with "
                f"`tailscale serve --https={port} off`, or use another --port."
            )
        result = self._run(["serve", "--bg", f"--https={port}", target], SERVE_TIMEOUT)
        if result is None:
            return NOT_INSTALLED
        if result.returncode != 0:
            # Serve or HTTPS certificates may need enabling; tailscale says
            # how, with a link, on stdout.
            said = " ".join((result.stdout + " " + result.stderr).split())
            return f"tailscale serve failed: {said or f'exit {result.returncode}'}"
        return None

    def unserve(self, port: int, timeout: float = SERVE_TIMEOUT) -> bool:
        """Remove the entry :meth:`serve` added, and only that one."""
        result = self._run(["serve", f"--https={port}", "off"], timeout)
        return result is not None and result.returncode == 0


@dataclass
class FakeCli:
    """A stand-in for the CLI in tests and doctests.

    >>> cli = FakeCli()
    >>> Tailscale(cli).serve(8765, "http://127.0.0.1:50000")
    >>> cli.served, cli.calls[-1]
    ({8765}, ['serve', '--bg', '--https=8765', 'http://127.0.0.1:50000'])
    >>> Tailscale(cli).unserve(8765)
    True
    >>> cli.served
    set()
    """

    installed: bool = True
    status: dict[str, object] = field(
        default_factory=lambda: {
            "BackendState": "Running",
            "Self": {"DNSName": "mac.tail1234.ts.net."},
        }
    )
    served: set[int] = field(default_factory=set)
    serve_error: str | None = None
    #: Raw stdout for ``status --json`` / ``serve status --json``, if set.
    status_stdout: str | None = None
    serve_status: CliResult | None = None
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str], timeout: float) -> CliResult | None:
        self.calls.append(list(args))
        if not self.installed:
            return None
        if list(args) == ["status", "--json"]:
            return CliResult(0, self.status_stdout or json.dumps(self.status))
        if list(args) == ["serve", "status", "--json"]:
            if self.serve_status is not None:
                return self.serve_status
            return CliResult(0, json.dumps({"TCP": {str(p): {} for p in self.served}}))
        port = int(args[-2].split("=")[1])  # --https=<port>
        if args[-1] == "off":
            self.served.discard(port)
            return CliResult(0)
        if self.serve_error is not None:
            return CliResult(1, self.serve_error)
        self.served.add(port)
        return CliResult(0)
