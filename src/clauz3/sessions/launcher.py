"""Own a local approval service and a restricted agent's lifetime.

The terminal and browser belong to the operator. Only submission credentials
reach the agent; signing and decision credentials stay in the service process.
This is harness-level confinement, not an OS sandbox against the same user.
"""

import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from clauz3.approvals import login_links
from clauz3.approvals.client import (
    APPROVAL_DECISION_TOKEN_ENV,
    APPROVAL_SERVICE_ENV,
    APPROVAL_TOKEN_ENV,
)
from clauz3.approvals.login_links import (
    check_handoff_fd,
    forget_link,
    hand_off_key,
    keep_link,
)
from clauz3.approvals.policy import load_approval_policy
from clauz3.approvals.qr import render_share_qr
from clauz3.approvals.receipts import SIGNING_KEY_ENV, VERIFY_KEY_ENV, generate_keypair
from clauz3.approvals.tailscale import Tailscale
from clauz3.libraries.health import layer_problem
from clauz3.libraries.install import InstallError
from clauz3.libraries.layout import domain_name, expand_import_roots
from clauz3.libraries.setup import choose_libraries
from clauz3.runner import discover_trusted_roots
from clauz3.sessions import providers
from clauz3.sessions.bridges import enabled_bridge_names
from clauz3.sessions.protected import (
    Snapshot,
    changes,
    relative_extras,
    take_snapshot,
)
from clauz3.sessions.records import (
    SessionRecord,
    load_protected_snapshot,
    load_session,
    save_protected_snapshot,
    save_session,
    selection_fingerprints,
    session_lease,
)
from clauz3.sessions.runs import (
    BRIDGE_TOKEN_ENV,
    PROOF_TIMEOUT_ENV,
    PROOF_WALL_TIMEOUT_ENV,
    proof_wall_timeout,
)
from clauz3.sessions.skills import snapshot_skills
from clauz3.sessions.terminal_bridge import (
    TERMINAL_ATTACHED_ENV,
    TERMINAL_ENV,
    read_input,
)
from clauz3.sessions.workspace_edit import (
    CLAUDE_EDIT_TOOLS,
    check_claude_tools,
    claude_deny_rules,
)
from clauz3.sessions.workspace_edit import (
    INSTRUCTIONS as WORKSPACE_EDIT_INSTRUCTIONS,
)

STARTUP_TIMEOUT = 15.0
WORKSPACE_EDIT_AGENTS = providers.WORKSPACE_EDIT_AGENTS
# The native-command configuration below was verified with this CLI version.
MIN_CLAUDE_VERSION = (2, 1, 283)
# Workspace edit also relies on Claude's permission-rule matching (deny-rule
# globs, gitignore folder semantics), verified with this version in CI.
WORKSPACE_EDIT_MIN_CLAUDE_VERSION = (2, 1, 325)
# The browser workspace runs the Claude bundled with the pinned claude-agent-acp
# adapter; CI runs the same deny-rule checks against that binary too.
WORKSPACE_EDIT_MIN_ADAPTER_CLAUDE_VERSION = (2, 1, 293)
SESSION_INSTRUCTIONS = """You are running inside a clauz3 session.
First read_skill(id="builtin:clauz3-authoring") for the supported Python subset
and submission workflow. Use list_skills for previews of tested recipes and
selected documentation; read_skill(id) returns inert text, never permissions.
Use mcp__clauz3__tools to discover the installed public effects and contracts.
Use mcp__clauz3__libraries (clauz3 libraries) to list/search available libraries.
Use mcp__clauz3__status to inspect a backgrounded run. Only an explicit
awaiting_approval phase means a pending approval request exists. A timeout or
unresolved proof never executes; do not infer success from a long-running call.
A proof deadline is not a disproof. approval_expired means nobody decided in
time and nothing ran; resubmit only when the user says the approver is ready.
This is read-only catalogue access; ask the user to install missing libraries
and restart the session. Only the selected project libraries can execute.
Submit Python source directly to mcp__clauz3__run (the clauz3 run command).
Import installed effects and contract helpers from cz3tools.<domain>.trusted.
Define main() with @clauz3.guarantee(...) decorators calling those helpers with
literal arguments. State meaningful guarantees matching the user's request.
The tool proves the program, waits for the user to approve in their browser,
and executes only after verifying a signed receipt. Failed proofs or denied
approvals do not execute. Do not invent tools or install new trusted code.
If these tools are unavailable or return no result, report that execution has
not happened.
"""
CLI_SESSION_INSTRUCTIONS = """
The user can inspect the session bridge with /mcp or exit and
restart clauz3 start. Native /status shows Claude session information, not
clauz3 proof or approval status. Native /skills does not list clauz3's selected
documentation; use list_skills and read_skill for that. Native commands are
operator controls, not additional tools or permission to bypass clauz3.
"""


# The bridge's tools, as Claude names them; nothing else is allowed.
SESSION_TOOLS = [
    f"mcp__clauz3__{name}"
    for name in ("run", "tools", "libraries", "status", "list_skills", "read_skill")
]

# Claude settings for a restricted session: no user or plugin hooks, connectors,
# plugins or executable skills.
CLAUDE_SESSION_SETTINGS: dict[str, object] = {
    "disableAllHooks": True,
    "disableClaudeAiConnectors": True,
    "enabledPlugins": {},
    # Keep operator commands without loading executable skills.
    # Empty setting sources exclude user/project skill directories.
    "disableBundledSkills": True,
    "disableSkillShellExecution": True,
    "syncClaudeAiSkills": False,
    "syncClaudeAiPlugins": False,
    # /doctor remains available despite disableBundledSkills.
    "skillOverrides": {"doctor": "off"},
}

# Claude CLI flags every session gets, and the one only restricted sessions add.
SESSION_CLI_FLAGS = ["--strict-mcp-config", "--no-chrome"]
RESTRICTED_ONLY_FLAGS = ["--restricted"]
RESTRICTED_CLI_FLAGS = [*SESSION_CLI_FLAGS, *RESTRICTED_ONLY_FLAGS]
# Environment every Claude this launcher starts gets.
AGENT_ENV = {"ENABLE_CLAUDEAI_MCP_SERVERS": "false"}

# Variables no agent, bridge or service inherits from the launching shell: stale
# clauz3 credentials (a signing key an operator once exported included) and
# another session's private plumbing.
SCRUBBED_ENV_PREFIXES = ["CLAUZ3_APPROVAL"]
SCRUBBED_ENV_NAMES = [
    "CLAUZ3_UI_CONFIG",
    "CLAUZ3_RUN_STATUS_FILE",
    "CLAUZ3_SESSION_LIFETIME_SOCKET",
    "CLAUZ3_SERVICE_ALLOWED_HOSTS",
    "CLAUZ3_BROWSER_URL",
    "CLAUZ3_ALLOWED_HOSTS",
    "CLAUZ3_DOT_DECISION_TOKEN",
    BRIDGE_TOKEN_ENV,
    TERMINAL_ENV,
    TERMINAL_ATTACHED_ENV,
]


def scrubbed_env_name(name: str) -> bool:
    """Whether ``name`` must not be inherited by a session's processes.

    >>> [scrubbed_env_name(n) for n in ["CLAUZ3_APPROVAL_SIGNING_KEY", "PATH"]]
    [True, False]
    """
    return name.startswith(tuple(SCRUBBED_ENV_PREFIXES)) or name in SCRUBBED_ENV_NAMES


def local_no_proxy(env: Mapping[str, str]) -> str:
    """``no_proxy`` extended so clients reach the loopback service directly.

    Both urllib and harness transports must, also in shells that proxy all
    HTTP traffic.

    >>> local_no_proxy({"NO_PROXY": "corp"})
    'corp,127.0.0.1,localhost'
    """
    return f"{env.get('no_proxy', env.get('NO_PROXY', ''))},127.0.0.1,localhost"


BROWSER_APPROVAL = "waits for the user to approve in their browser"
EMBEDDED_HOST = """
The host application shows approval requests to the user in its own
approvals panel; there is no browser page and no terminal for this session.
"""
EMBEDDED_INSTRUCTIONS = (
    SESSION_INSTRUCTIONS.replace(
        BROWSER_APPROVAL, "waits for the user to approve in the host's panel"
    )
    + EMBEDDED_HOST
    + "All file access and effects must go through installed tools and clauz3 run.\n"
)


def embedded_session(
    *,
    session_id: str,
    bridge: list[str],
    runner_env: dict[str, str],
    no_proxy: str,
    workspace_edit_deny: list[str] | None = None,
) -> dict[str, object]:
    """What an embedding host needs to drive a restricted Claude session itself.

    With ``workspace_edit_deny`` the spec is the workspace-edit tier instead:
    ``Read``, ``Edit`` and ``Write`` besides the bridge, these deny rules,
    and ``verify``: the host must compare the ``tools`` and ``mcp_servers``
    of Claude's ``system``/``init`` event with it exactly, as clauz3 start's
    probe does (as sets: order does not matter), and stop the session on any
    difference. The host's Claude binary and configuration must live outside
    the project, which clauz3 cannot check for it. The bridge refuses runs
    after protected-path changes either way.

    The host (for example Orca's SDK chat) starts Claude with exactly these
    options: the bridge as the only MCP server, only the bridge's tools, no
    built-in tools, no setting sources, these settings, these CLI flags and
    this agent environment: the same restriction set the terminal launch
    applies. The bridge's environment carries the submission token and
    verifying key, never the decision token or signing key, and the
    ``no_proxy`` that lets it reach the loopback service. The host must also
    remove the ``env_unset`` variables from the agent's environment before
    adding these, as the terminal launch does, and should refuse a Claude
    older than ``min_claude_version``, which the restriction set was verified
    against.

    >>> spec = embedded_session(session_id="s1", bridge=["py", "-m", "b"],
    ...     runner_env={"CLAUZ3_APPROVAL_TOKEN": "submit"}, no_proxy="lo")
    >>> spec["mcp_server"]["env"]
    {'CLAUZ3_APPROVAL_TOKEN': 'submit', 'no_proxy': 'lo', 'NO_PROXY': 'lo'}
    >>> spec["env_unset"]["prefixes"], spec["min_claude_version"]
    (['CLAUZ3_APPROVAL'], '2.1.283')
    >>> spec["tools"], spec["setting_sources"], spec["allowed_tools"][0]
    ([], [], 'mcp__clauz3__run')
    >>> spec["cli_flags"]
    ['--strict-mcp-config', '--no-chrome', '--restricted']
    >>> spec["agent_env"]["ENABLE_CLAUDEAI_MCP_SERVERS"]
    'false'
    >>> "browser" in spec["instructions"].split("there is no browser page")[0]
    False
    """
    local = {"no_proxy": no_proxy, "NO_PROXY": no_proxy}
    edit = workspace_edit_deny is not None
    settings: dict[str, object] = dict(CLAUDE_SESSION_SETTINGS)
    if edit:
        settings["permissions"] = {"deny": workspace_edit_deny}
    return {
        "session_id": session_id,
        "mcp_server_name": "clauz3",
        "mcp_server": {
            "command": bridge[0],
            "args": bridge[1:],
            "env": {**runner_env, **local},
        },
        "allowed_tools": [*SESSION_TOOLS, *(CLAUDE_EDIT_TOOLS if edit else ())],
        "tools": list(CLAUDE_EDIT_TOOLS) if edit else [],
        "setting_sources": [],
        "settings": settings,
        "workspace_edit": edit,
        **(
            {
                "verify": {
                    "tools": [*CLAUDE_EDIT_TOOLS, *SESSION_TOOLS],
                    "mcp_servers": ["clauz3"],
                }
            }
            if edit
            else {}
        ),
        "permission_mode": "dontAsk",
        "cli_flags": list(RESTRICTED_CLI_FLAGS),
        "agent_env": {**AGENT_ENV, **local},
        "env_unset": {
            "prefixes": list(SCRUBBED_ENV_PREFIXES),
            "names": list(SCRUBBED_ENV_NAMES),
        },
        "min_claude_version": ".".join(
            map(str, WORKSPACE_EDIT_MIN_CLAUDE_VERSION if edit else MIN_CLAUDE_VERSION)
        ),
        # One file-access rule, as for clauz3 start: the tier's own.
        "instructions": (
            SESSION_INSTRUCTIONS.replace(
                BROWSER_APPROVAL, "waits for the user to approve in the host's panel"
            )
            + EMBEDDED_HOST
            + WORKSPACE_EDIT_INSTRUCTIONS
            if edit
            else EMBEDDED_INSTRUCTIONS
        ),
    }


def _check_host_stdin(stdin: object) -> int:
    """The descriptor of a host-held pipe or socket on standard input.

    An embedded session lives until the host closes it, so a closed standard
    input, a terminal, ``/dev/null`` or a file would end it at once or never.

    >>> _check_host_stdin(None)  # doctest: +ELLIPSIS
    Traceback (most recent call last):
    ...
    clauz3.sessions.launcher.StartError: --embedded needs standard input ...
    >>> read, write = os.pipe()
    >>> with os.fdopen(read) as pipe:
    ...     _check_host_stdin(pipe) == read
    True
    >>> os.close(write)
    """
    fileno = getattr(stdin, "fileno", None)
    fd = fileno() if callable(fileno) else -1
    mode = os.fstat(fd).st_mode if isinstance(fd, int) and fd >= 0 else 0
    if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        raise StartError(
            "--embedded needs standard input to be a pipe or socket the host keeps open"
        )
    return int(fd)


def _wait_for_host(service: subprocess.Popen[bytes], stdin: int) -> int:
    """Serve until the host closes our standard input or the service dies."""
    while True:
        if service.poll() is not None:
            raise StartError("approval service exited")
        ready, _, _ = select.select([stdin], [], [], 0.2)
        if ready and not os.read(stdin, 4096):
            return 0


class StartError(Exception):
    """The session could not start or its approval service failed."""


class _Terminated(BaseException):
    pass


def _check_claude_version(
    executable: str,
    required: tuple[int, int, int] = MIN_CLAUDE_VERSION,
    env: Mapping[str, str] | None = None,
) -> None:
    minimum = ".".join(map(str, required))
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=STARTUP_TIMEOUT,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StartError(
            f"could not check Claude Code version; {minimum} or newer is required"
        ) from exc
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+) \(Claude Code\)", result.stdout.strip())
    if result.returncode or match is None:
        raise StartError(
            f"could not identify Claude Code version; {minimum} or newer is required"
        )
    if tuple(map(int, match.groups())) < required:
        raise StartError(
            f"Claude Code {minimum} or newer is required for this session's "
            f"native-command and permission-rule handling; found "
            f"{match.group(0)}. Update Claude Code and retry."
        )


@contextmanager
def _handle_termination() -> Iterator[None]:
    def terminate(signum: int, frame: FrameType | None) -> None:
        raise _Terminated

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _stop_hint() -> str:
    """How to stop this process: Ctrl-C reaches only a foreground job.

    A job started with ``&`` or ``nohup`` is not the terminal's foreground
    job, and a non-interactive shell also starts it with SIGINT ignored, so
    only SIGTERM (``kill``) stops it. SIGTERM shuts down like Ctrl-C.
    """
    kill = f"`kill {os.getpid()}`"
    if not _ctrl_c_reaches():
        return f"It is running in the background; stop it with {kill}."
    return f"Press Ctrl-C to stop (or run {kill} from another shell)."


def _ctrl_c_reaches() -> bool:
    """Whether Ctrl-C in this process's terminal would interrupt it.

    The terminal is the first of stdin and stderr that is one, so a
    foreground ``clauz3 ui < /dev/null`` still counts.
    """
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        return False
    terminal = next((s for s in (sys.stdin, sys.stderr) if s.isatty()), None)
    return terminal is not None and _foreground(terminal.fileno())


def _foreground_terminal() -> bool:
    """Whether stdin is this process's terminal and it is the foreground job."""
    return sys.stdin.isatty() and _foreground(sys.stdin.fileno())


def _foreground(fd: int) -> bool:
    """Whether this process is the foreground job of the terminal ``fd``."""
    try:
        foreground = os.tcgetpgrp(fd)
    except OSError:
        # ENOTTY: a terminal, but not this process's controlling terminal.
        return False
    return foreground == os.getpgrp()


#: How long the relay waits for the terminal bridge to say it attached.
BRIDGE_ATTACH_TIMEOUT = 15.0


def _relay(source: int, target: int, attached: int) -> None:
    """Copy the operator's typing to the service while the bridge listens.

    The launcher, which the shell's job control governs, is the only process
    that reads the terminal. Stopped (Ctrl-Z) or put in the background, it
    stops reading, so the service never takes what is typed into the shell;
    if it exits, the service's input ends.

    The bridge writes a byte to ``attached`` once it listens and closes it
    when it detaches. Nothing is read from the terminal before that byte, and
    reading stops as soon as the bridge closes it, so no line typed after
    ``/quit`` is taken. A bridge that never attaches is reported here, where
    the operator is typing.
    """
    ready, _, _ = select.select([attached], [], [], BRIDGE_ATTACH_TIMEOUT)
    if ready and os.read(attached, 1):
        while True:
            readable, _, _ = select.select([source, attached], [], [])
            if attached in readable:
                break  # the bridge detached
            chunk = read_input(source)
            if not chunk:
                break  # Ctrl-D or a hangup: the bridge's input ends too
            try:
                os.write(target, chunk)
            except BrokenPipeError:
                break  # the service exited
    else:
        print(
            "The terminal bridge did not start, so typing here does nothing; "
            "use the browser.",
            file=sys.stderr,
            flush=True,
        )
    os.close(target)
    os.close(attached)


def _stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _wait_ready(process: subprocess.Popen[bytes], url: str) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise StartError("approval service exited before becoming ready")
        try:
            with opener.open(f"{url}/health", timeout=0.25) as response:
                if json.load(response) == {"ok": True}:
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(0.05)
    raise StartError("approval service did not become ready within 15 seconds")


def _start_remote(url: str, decision: str, *, show_qr: bool, via: str = "lan") -> None:
    """Turn on remote control through the service's loopback API.

    The share URL holds the remote credential, so it is shown only as a QR
    on an interactive terminal (``--no-qr`` suppresses that too) and never as
    text. Through Tailscale the terminal shows no QR at all: tailscaled
    reaches the service from loopback, so clauz3 cannot refuse a program
    here that read the code from the terminal, as it does on the LAN. A
    refusal, such as no private LAN address, leaves the local workspace
    running.
    """
    request = Request(
        f"{url}/api/remote/start?via={via}",
        method="POST",
        headers={"Authorization": f"Bearer {decision}"},
    )
    try:
        # Through Tailscale the service may wait on several CLI calls.
        timeout = 40 if via == "tailscale" else 10
        with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
            snapshot = json.load(response)
    except HTTPError as exc:
        detail = exc.reason
        if exc.headers.get_content_type() == "application/json":
            payload = json.loads(exc.read())
            if isinstance(payload, dict) and "detail" in payload:
                detail = payload["detail"]
        print(f"Remote control did not start: {detail}", file=sys.stderr)
        return
    except OSError as exc:  # unreachable service or timeout: keep the UI running
        print(f"Remote control did not start: {exc}", file=sys.stderr)
        return
    print(
        f"Remote control: on at {snapshot['origin']}. Anyone holding its QR code "
        "can approve actions. "
        + (
            "HTTPS through Tailscale: open it on a device on your tailnet."
            if via == "tailscale"
            else "Plain HTTP: use a network you trust."
        ),
        file=sys.stderr,
    )
    if via == "lan" and show_qr and render_share_qr(sys.stderr, snapshot["share_url"]):
        print("Scan this with your phone's camera.", file=sys.stderr)
    else:
        print(
            "Scan the QR code in the workspace's Remote control sheet.",
            file=sys.stderr,
        )
    print("Stop it from that sheet, or stop clauz3.", file=sys.stderr, flush=True)


def _bridge_command(cwd: Path, roots: list[Path]) -> list[str]:
    return [
        sys.executable,
        "-P",
        "-m",
        "clauz3.sessions.tools",
        str(cwd),
        *[str(root) for root in roots],
    ]


def _session_bridge_command(
    cwd: Path,
    roots: list[Path],
    skills_snapshot: Path | None,
    protected_snapshot: Path | None = None,
) -> list[str]:
    command = _bridge_command(cwd, roots)
    if skills_snapshot is not None:
        command += ["--skills-snapshot", str(skills_snapshot)]
    if protected_snapshot is not None:
        command += ["--protected-snapshot", str(protected_snapshot)]
    return command


def _check_bridge(
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    skills_snapshot: Path | None = None,
    protected_snapshot: Path | None = None,
) -> None:
    # Probe in the exact interpreter and working directory Claude will use.
    # A development lockfile can hide incompatible dependencies in uvx/wheels.
    bridge = _session_bridge_command(cwd, roots, skills_snapshot, protected_snapshot)
    try:
        result = subprocess.run(
            [*bridge, "--check"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=STARTUP_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise StartError(
            "MCP bridge startup check timed out; agent not started"
        ) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-4000:]
        raise StartError(
            "MCP bridge could not start; agent not started. "
            "Check the clauz3 installation (requires mcp>=1.0,<2).\n" + detail
        )
    try:
        names = json.loads(result.stdout)
    except ValueError as exc:
        raise StartError("MCP bridge startup check returned invalid output") from exc
    expected = ["libraries", "run", "status", "tools", "list_skills", "read_skill"]
    if (
        not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or sorted(names) != sorted(expected)
    ):
        raise StartError("MCP bridge is missing the expected session tools")


def _http_bridge_config(url: str, token: str) -> dict[str, object]:
    """Claude's MCP entry for a bridge the trusted launcher runs itself.

    >>> config = _http_bridge_config("http://127.0.0.1:5/mcp", "t")
    >>> config["type"], config["headers"]
    ('http', {'Authorization': 'Bearer t'})
    """
    return {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {token}"}}


def _write_http_bridge_config(directory: Path, url: str, token: str) -> Path:
    """Claude's ``--mcp-config`` for the HTTP bridge, as a file only we can read.

    The bearer token lets its holder run programs in the launcher's trusted
    environment, so it must not be in Claude's argv, which other local users
    can read (``/proc/<pid>/cmdline``, ``ps``). The file lives in the session's
    private temporary directory and goes with it.
    """
    path = directory / "mcp-config.json"
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump({"mcpServers": {"clauz3": _http_bridge_config(url, token)}}, stream)
    return path


def _start_http_bridge(
    command: list[str], *, cwd: Path, env: dict[str, str], log: Path
) -> tuple[subprocess.Popen[bytes], tuple[str, str]]:
    """Serve the bridge from this (trusted) process over loopback HTTP.

    Started by Claude as a stdio server, the bridge and the workers that run
    approved programs would be the agent's children, inheriting whatever
    environment and OS sandbox the host gives the agent. Here they are the
    launcher's children with its environment; the agent reaches the six tools
    over HTTP with a per-session bearer token and nothing else.

    Returns once the bridge answers HTTP (401 without the token); the agent is
    never started against a bridge that failed to serve. Its stderr goes to
    ``log``, whose last line explains a failed start.
    """
    token = secrets.token_urlsafe(32)
    # Bind here and hand the bridge the descriptor, as for the service: the
    # port is never released, so no other process can take it between choosing
    # it and serving, and connections queue until the bridge accepts them.
    with socket.socket() as listener, log.open("wb") as stderr:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        bridge = subprocess.Popen(
            [*command, "--http-fd", str(listener.fileno())],
            cwd=cwd,
            env={**env, BRIDGE_TOKEN_ENV: token},
            stdin=subprocess.DEVNULL,
            # The agent owns the terminal; the bridge's output must not reach it.
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            pass_fds=(listener.fileno(),),
            start_new_session=True,
        )
    url = f"http://127.0.0.1:{port}/mcp"
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while True:
        if bridge.poll() is not None:
            reason = _last_line(log)
            raise StartError(
                f"MCP bridge exited before serving; agent not started ({reason})"
            )
        try:
            opener.open(url, timeout=1).close()
        except HTTPError as exc:
            if exc.code == 401:
                return bridge, (url, token)
            _stop(bridge)
            raise StartError(
                f"MCP bridge answered {exc.code} without its token"
            ) from exc
        except OSError:
            # Not serving yet (refused, or reset by a bridge that is exiting).
            if time.monotonic() > deadline:
                _stop(bridge)
                raise StartError(
                    "MCP bridge did not start serving; agent not started"
                ) from None
            time.sleep(0.1)
        else:
            _stop(bridge)
            raise StartError("MCP bridge served a request without its token")


def _last_line(log: Path) -> str:
    """The last line a failed bridge wrote (its exception), at most 300 chars.

    >>> import tempfile
    >>> with tempfile.TemporaryDirectory() as d:
    ...     log = Path(d) / "log"
    ...     _ = log.write_text("Traceback ...\\nOSError: bad fd\\n")
    ...     _last_line(log)
    'OSError: bad fd'
    """
    lines = log.read_text(errors="replace").strip().splitlines()
    return lines[-1][:300] if lines else "no output"


def _claude_command(
    executable: str,
    *,
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    model: str | None,
    prompt: str | None,
    unrestricted: bool,
    skills_snapshot: Path | None = None,
    session_id: str | None = None,
    resume: bool = False,
    protected_snapshot: Path | None = None,
    workspace_edit_deny: list[str] | None = None,
    bridge: list[str] | None = None,
    bridge_http_config: Path | None = None,
) -> list[str]:
    """The Claude command line; ``workspace_edit_deny`` selects workspace edit.

    A workspace-edit session gets Read, Edit and Write besides the bridge, and
    these ``Edit(...)`` deny rules for the protected paths.
    ``bridge_http_config`` is the private config file of a bridge the launcher
    serves over HTTP (``_write_http_bridge_config``); without it Claude starts
    the bridge itself over stdio.
    """
    # Inline configuration is session-local: no project or user files to edit
    # or restore. The bridge accepts source, never a shell command or root flags.
    workspace_edit = workspace_edit_deny is not None
    if bridge is None:
        bridge = _session_bridge_command(
            cwd, roots, skills_snapshot, protected_snapshot
        )
    config = {
        "mcpServers": {
            "clauz3": {
                "command": bridge[0],
                "args": bridge[1:],
                "env": env,
            }
        }
    }
    settings = dict(CLAUDE_SESSION_SETTINGS)
    allowed = list(SESSION_TOOLS)
    if workspace_edit:
        settings["permissions"] = {"deny": workspace_edit_deny}
        allowed += CLAUDE_EDIT_TOOLS
    command = [
        executable,
        *SESSION_CLI_FLAGS,
        "--mcp-config",
        str(bridge_http_config) if bridge_http_config else json.dumps(config),
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings),
        "--allowedTools",
        ",".join(allowed),
        "--append-system-prompt",
        SESSION_INSTRUCTIONS
        + CLI_SESSION_INSTRUCTIONS
        + (
            "Debug mode: you may also use native tools directly; they bypass "
            "clauz3 proofs and approval."
            if unrestricted
            else WORKSPACE_EDIT_INSTRUCTIONS
            if workspace_edit
            else "All file access and effects must go through installed tools "
            "and clauz3 run."
        ),
    ]
    if not unrestricted:
        command += RESTRICTED_ONLY_FLAGS
        tools = ",".join(CLAUDE_EDIT_TOOLS) if workspace_edit else ""
        command += ["--tools", tools, "--permission-mode", "dontAsk"]
    else:
        command += ["--permission-mode", "default"]
    if session_id is not None:
        command += ["--resume" if resume else "--session-id", session_id]
    if model is not None:
        command += ["--model", model]
    if prompt is not None:
        command += ["--", prompt]
    return command


def start_session(
    *,
    agent: str,
    host: str = "127.0.0.1",
    allowed_hosts: list[str] | None = None,
    browser_url: str | None = None,
    port: int = 0,
    policy: Path | None = None,
    open_browser: bool = True,
    model: str | None = None,
    prompt: str | None = None,
    unrestricted: bool = False,
    setup: bool = False,
    skills_dirs: list[Path] | None = None,
    browser_ui: bool = False,
    tutorial: bool = False,
    approver_key_fd: int | None = None,
    max_sessions: int | None = None,
    remote: Literal["lan", "tailscale"] | None = None,
    show_qr: bool = True,
    embedded: bool = False,
    workspace_edit: bool = False,
    bridge_outside_agent: bool = False,
    _resume: SessionRecord | None = None,
) -> int:
    """Start in the current directory, returning the agent's exit status.

    The approver key is never printed. It reaches the approver through the
    browser, the private link file read by ``clauz3 login-url``, or, with
    ``approver_key_fd``, a descriptor inherited from a trusted parent process.
    """
    if remote and host != "127.0.0.1":
        raise StartError(
            "--remote and --tailscale add their own listener; they cannot be "
            "combined with --host"
        )
    if workspace_edit:
        _check_workspace_edit(agent=agent, unrestricted=unrestricted)
        if tutorial:
            raise StartError("The tutorial requires a restricted browser UI session")
    host_stdin = -1
    if embedded:
        _check_embedded(
            agent=agent,
            approver_key_fd=approver_key_fd,
            unrestricted=unrestricted,
            browser_ui=browser_ui,
            prompt=prompt,
            model=model,
            remote=remote,
        )
        host_stdin = _check_host_stdin(sys.stdin)
    if bridge_outside_agent and (agent != "claude" or browser_ui or embedded):
        raise StartError(
            "--bridge-outside-agent applies to a terminal claude session only"
        )
    if remote == "tailscale":
        tailscale = Tailscale().status()
        if tailscale.name is None:
            raise StartError(f"--tailscale: {tailscale.reason}")
    try:
        providers.check_mode(agent, unrestricted, browser_ui=browser_ui)
        if approver_key_fd is not None:
            check_handoff_fd(approver_key_fd)
    except ValueError as exc:
        raise StartError(str(exc)) from exc
    use_acp = browser_ui or agent != "claude"
    if os.name != "posix":
        raise StartError("clauz3 start currently supports macOS and Linux")
    try:
        proof_wall_timeout()  # Also checks the CPU budget it is measured against.
    except ValueError as exc:
        raise StartError(str(exc)) from exc
    executable: str | None
    if agent != "claude":
        try:
            agent_command = providers.command(agent)
            providers.check_runtime(agent, agent_command, unrestricted)
        except ValueError as exc:
            raise StartError(str(exc)) from exc
        executable = agent_command[0]
    elif embedded:
        # The host runs its own Claude; nothing is started here.
        executable = agent
        agent_command = []
    else:
        executable = shutil.which("claude-agent-acp" if browser_ui else agent)
        agent_command = [executable] if executable else []
    if executable is None:
        if browser_ui:
            raise StartError(
                "install the UI adapter: npm install -g "
                "@agentclientprotocol/claude-agent-acp@0.89.1"
            )
        raise StartError("claude is not on PATH; install Claude Code and sign in first")
    if browser_ui and agent == "claude":
        from clauz3.sessions.chat import check_adapter

        try:
            check_adapter(executable)
        except ValueError as exc:
            raise StartError(str(exc)) from exc
    if not 0 <= port <= 65535:
        raise StartError("--port must be between 0 and 65535")
    # The policy file and every fact file it loads are approval authority.
    policy_data: tuple[Path, ...] = ()
    if policy is not None:
        policy = policy.resolve()
        policy_data = tuple(path for path, _ in load_approval_policy(policy).sources)
    cwd = Path.cwd().resolve()
    if workspace_edit:
        # This process and everything it starts look programs up outside the
        # project only.
        os.environ["PATH"] = outside_path(cwd, os.environ.get("PATH", ""))
        _check_runtime_outside(
            cwd,
            [
                # The interpreter or executable that starts the agent and, for
                # Pi and Antigravity, the native CLI it wraps (its last part).
                *([agent_command[0], agent_command[-1]] if agent_command else []),
                # An embedded host runs its own Claude: there is none here.
                *([executable] if executable and not embedded else []),
                # Restricted Pi runs its SDK under Node and reads its auth and
                # settings from its agent folder.
                *([node] if agent == "pi" and (node := shutil.which("node")) else []),
                *([pi_agent_dir()] if agent == "pi" else []),
            ],
        )
    if tutorial and (not browser_ui or unrestricted or workspace_edit):
        raise StartError("The tutorial requires a restricted browser UI session")
    roots = (
        []
        if tutorial
        else discover_trusted_roots(import_roots=expand_import_roots([cwd]))
    )
    if _resume is None and not browser_ui and (setup or not roots):
        if not sys.stdin.isatty():
            raise StartError(
                "no installed tools or --setup requested without a terminal; "
                "browse with clauz3 libraries, then install with "
                "clauz3 install stdlib:filesystem"
            )
        try:
            if not choose_libraries(cwd):
                return 0
        except KeyboardInterrupt:
            return 130
        except (InstallError, OSError, ValueError) as exc:
            raise StartError(str(exc)) from exc
        roots = discover_trusted_roots(import_roots=expand_import_roots([cwd]))
    # Roots were discovered from these import roots, so the layout is valid;
    # a tutorial session has none and needs no check.
    import_roots = expand_import_roots([cwd]) if roots else []
    for root in roots:
        if problem := layer_problem(root, import_roots):
            print(f"Warning: {problem}", file=sys.stderr)
    folders = [
        folder.expanduser().resolve(strict=True) for folder in (skills_dirs or [])
    ]
    skills = snapshot_skills(folders)
    if folders:
        print(f"Selected skill documents: {len(skills)}", file=sys.stderr)
        if not skills:
            print(
                "Warning: no SKILL.md documents found in the selected folders.",
                file=sys.stderr,
            )
    selection = selection_fingerprints(cwd, roots, policy, skills, policy_data[1:])
    if _resume is not None:
        changed = [
            name for name in selection if selection[name] != _resume.selection.get(name)
        ]
        if changed:
            raise StartError(
                "cannot resume: selected "
                + ", ".join(changed)
                + " changed; use clauz3 start to review a new session selection"
            )
    if not use_acp and not embedded:
        _check_claude_version(
            executable,
            WORKSPACE_EDIT_MIN_CLAUDE_VERSION if workspace_edit else MIN_CLAUDE_VERSION,
        )
    record = _resume or SessionRecord(
        session_id=str(uuid4()),
        cwd=str(cwd),
        agent=agent,
        model=model,
        unrestricted=unrestricted,
        workspace_edit=workspace_edit,
        policy=str(policy) if policy else None,
        skills_dirs=list(map(str, folders)),
        selection=selection,
        bridge_outside_agent=bridge_outside_agent,
    )
    signing, verifying = generate_keypair()
    submission = secrets.token_urlsafe(32)
    env_decision_token = os.environ.get("CLAUZ3_DOT_DECISION_TOKEN")
    decision = env_decision_token or secrets.token_urlsafe(32)
    if secrets.compare_digest(decision.encode(), submission.encode()):
        submission = secrets.token_urlsafe(32)
    effective_browser_url = (
        browser_url
        if browser_url is not None
        else (os.environ.get("CLAUZ3_BROWSER_URL") or None)
    )
    extra_hosts = [
        h.strip()
        for h in [
            *(allowed_hosts or []),
            *os.environ.get("CLAUZ3_ALLOWED_HOSTS", "").split(","),
        ]
        if h.strip()
    ]
    configured_hosts = (
        sorted({"127.0.0.1", "localhost", host, *extra_hosts})
        if host != "127.0.0.1" or extra_hosts
        else ["127.0.0.1"]
    )
    # Never inherit stale clauz3 credentials, including a private signing key
    # previously exported by the operator in this shell.
    base_env = {k: v for k, v in os.environ.items() if not scrubbed_env_name(k)}
    base_env["no_proxy"] = base_env["NO_PROXY"] = local_no_proxy(base_env)
    protected_extra = relative_extras(cwd, [*policy_data, *folders])
    deny = None
    if workspace_edit:
        # Proofs must not leave bytecode caches in protected folders.
        base_env["PYTHONDONTWRITEBYTECODE"] = "1"
        if agent == "claude":
            try:
                deny = claude_deny_rules(cwd, protected_extra)
            except ValueError as exc:
                raise StartError(str(exc)) from exc
    service: subprocess.Popen[bytes] | None = None
    harness: subprocess.Popen[bytes] | None = None
    bridge: subprocess.Popen[bytes] | None = None
    saved_link: str | None = None
    # The terminal chat bridge reads what the operator types here, relayed
    # by this process; otherwise the service gets no input at all.
    # (input read, input write, attached read, attached write)
    relay: tuple[int, int, int, int] | None = None
    operator_terminal = None
    if browser_ui and "terminal" in enabled_bridge_names():
        if _foreground_terminal():
            operator_terminal = os.ttyname(sys.stdin.fileno())
            relay = (*os.pipe(), *os.pipe())
        else:
            print(
                "The terminal bridge is off: clauz3 ui is not the foreground "
                "job of an interactive terminal.",
                file=sys.stderr,
            )
    try:
        with (
            _handle_termination(),
            session_lease(record.session_id),
            tempfile.TemporaryDirectory(prefix="clauz3-session-") as session_directory,
            socket.socket() as listener,
            tempfile.TemporaryFile() as log,
        ):
            skills_snapshot = None
            if folders:
                skills_snapshot = Path(session_directory) / "skills.json"
                skills_snapshot.write_text(
                    json.dumps([skill.record() for skill in skills])
                )
            protected_snapshot = None
            snapshot = None
            # One snapshot for the whole server: every bridge it issues, in
            # every conversation, enforces it.
            if workspace_edit:
                if _resume is not None:
                    # A resume continues the original session: protected
                    # changes made since it started are not silently accepted.
                    try:
                        original = Snapshot.from_json(
                            load_protected_snapshot(record.session_id)
                        )
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        raise StartError(
                            "cannot resume: this session's protected-path snapshot "
                            "is missing or damaged; use clauz3 start for a new "
                            "session"
                        ) from exc
                    if found := changes(original):
                        raise StartError(
                            "cannot resume: protected paths changed since this "
                            "session started: "
                            + ", ".join(found[:10])
                            + "; review them and use clauz3 start for a new session"
                        )
                # Taken before any agent starts, outside the project.
                try:
                    snapshot = take_snapshot(cwd, protected_extra)
                except ValueError as exc:  # git cannot read the configuration
                    raise StartError(str(exc)) from exc
                protected_snapshot = Path(session_directory) / "protected.json"
                protected_snapshot.write_text(snapshot.to_json())
            _check_bridge(cwd, roots, base_env, skills_snapshot, protected_snapshot)
            print(
                "MCP bridge checked: run, tools, libraries, status, "
                "list_skills, read_skill. "
                + (
                    "Agent slash commands are disabled in this workspace. "
                    if use_acp
                    else ""
                    if embedded
                    else "Use /mcp for connection diagnostics. "
                )
                + "Use list_skills/read_skill for selected documentation.",
                file=sys.stderr,
            )
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind((host, port))
            except OSError as exc:
                raise StartError(f"could not bind {host}:{port}: {exc}") from exc
            listener.listen()
            bound_port = listener.getsockname()[1]
            connect_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
            url = f"http://{connect_host}:{bound_port}"
            runner_env = {
                APPROVAL_SERVICE_ENV: url,
                APPROVAL_TOKEN_ENV: submission,
                VERIFY_KEY_ENV: verifying,
            }
            for name in (
                PROOF_TIMEOUT_ENV,
                PROOF_WALL_TIMEOUT_ENV,
                "PYTHONDONTWRITEBYTECODE",
            ):
                if name in base_env:
                    runner_env[name] = base_env[name]
            service_env = {
                **base_env,
                APPROVAL_TOKEN_ENV: submission,
                APPROVAL_DECISION_TOKEN_ENV: decision,
                SIGNING_KEY_ENV: signing,
                "CLAUZ3_SERVICE_ALLOWED_HOSTS": json.dumps(configured_hosts),
            }
            if operator_terminal is not None and relay is not None:
                # Where the bridge writes (it reads only the relayed input),
                # and the descriptor it reports attaching and detaching on.
                service_env[TERMINAL_ENV] = operator_terminal
                service_env[TERMINAL_ATTACHED_ENV] = str(relay[3])
            if use_acp:
                config_path = Path(session_directory) / "ui.json"
                config_path.write_text(
                    json.dumps(
                        {
                            "tutorial": tutorial,
                            "agent": agent,
                            "unrestricted": unrestricted,
                            # Rules are computed when a conversation arms.
                            "workspace_edit": {} if workspace_edit else None,
                            "workspace_edit_available": workspace_edit,
                            "protected_extra": list(protected_extra),
                            "select_provider": browser_ui,
                            "command": agent_command,
                            "cwd": str(cwd),
                            "bridge": _session_bridge_command(
                                cwd, roots, skills_snapshot, protected_snapshot
                            ),
                            "runner_env": runner_env,
                            "model": model,
                            "prompt": prompt,
                            "status_file": str(Path(session_directory) / "runs.json"),
                            "libraries": [domain_name(cwd, root) for root in roots],
                            "manage_libraries": True,
                            "show_libraries": setup or not roots,
                            "browser_url": effective_browser_url,
                            **(
                                {"max_sessions": max_sessions}
                                if max_sessions is not None
                                else {}
                            ),
                        }
                    )
                )
                config_path.chmod(0o600)
                if browser_ui:
                    service_env["CLAUZ3_UI_CONFIG"] = str(config_path)
            service_command = [
                sys.executable,
                "-P",
                "-m",
                "clauz3.sessions.service",
                str(listener.fileno()),
                str(cwd),
                json.dumps([str(p) for p in roots]),
            ]
            if policy is not None:
                service_command.append(str(policy))
            try:
                service = subprocess.Popen(
                    service_command,
                    cwd=cwd,
                    env=service_env,
                    stdin=subprocess.DEVNULL if relay is None else relay[0],
                    stdout=log,
                    stderr=log,
                    pass_fds=(listener.fileno(), *(relay[3:] if relay else ())),
                    start_new_session=True,
                )
                try:
                    _wait_ready(service, url)
                except StartError:
                    # Surface the known lease error without exposing arbitrary
                    # service logs, which may contain operator credentials.
                    log.seek(0, os.SEEK_END)
                    log.seek(max(0, log.tell() - 8192))
                    if b"This project already has a running workspace UI" in log.read():
                        raise StartError(
                            "This project already has a running workspace UI"
                        ) from None
                    raise
                listener.close()
                if relay is not None:
                    # The service holds its ends now.
                    os.close(relay[0])
                    os.close(relay[3])
                    threading.Thread(
                        target=_relay,
                        args=(sys.stdin.fileno(), relay[1], relay[2]),
                        daemon=True,
                    ).start()
                    relay = None  # the relay thread owns the rest
                login_url = f"{url}/ui/login?key={decision}"
                if embedded and approver_key_fd is not None:
                    # No session record is saved: the host owns the agent's
                    # conversation, so `clauz3 resume` has nothing to resume.
                    # One line: the key and everything the host needs to run
                    # the agent. Nothing secret is printed.
                    hand_off_key(
                        approver_key_fd,
                        url,
                        decision,
                        embedded_session(
                            session_id=record.session_id,
                            bridge=_session_bridge_command(
                                cwd, roots, skills_snapshot, protected_snapshot
                            ),
                            runner_env=runner_env,
                            no_proxy=base_env["no_proxy"],
                            workspace_edit_deny=deny,
                        ),
                    )
                    print(
                        f"Approval service: {url}\n"
                        "Approver UI: sign-in key handed to the host process.\n"
                        f"Clauz3 session: {record.session_id} (embedded)",
                        file=sys.stderr,
                        flush=True,
                    )
                    return _wait_for_host(service, host_stdin)
                if approver_key_fd is not None:
                    # The host owns delivery; keep no copy on disk.
                    hand_off_key(approver_key_fd, url, decision)
                elif not env_decision_token and keep_link(login_url):
                    saved_link = login_url
                print(f"Approval service: {url}", file=sys.stderr)
                # Looked up at call time so tests can stand in for the browser.
                opened = open_browser and login_links.open_in_browser(login_url)
                if env_decision_token:
                    print(
                        "Approver UI: sign in with your configured "
                        "CLAUZ3_DOT_DECISION_TOKEN at /ui/login?key=<token>",
                        file=sys.stderr,
                        flush=True,
                    )
                elif approver_key_fd is not None:
                    print(
                        "Approver UI: sign-in key handed to the host process.",
                        file=sys.stderr,
                        flush=True,
                    )
                elif opened:
                    # The key changes on every start, signing out open tabs.
                    print(
                        "Approver UI opened in your browser."
                        + (
                            " Signed out later? Run `clauz3 login-url`."
                            if saved_link is not None
                            else ""
                        ),
                        file=sys.stderr,
                        flush=True,
                    )
                elif saved_link is not None:
                    print(
                        "Approver UI: run `clauz3 login-url` to open it in your "
                        "browser, or `clauz3 login-url --print` in a private "
                        "terminal.",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    raise StartError(
                        "could not open a browser or save the approver sign-in "
                        "link; set CLAUZ3_DOT_DECISION_TOKEN to choose the "
                        "approver key yourself"
                    )
                if remote:
                    _start_remote(url, decision, show_qr=show_qr, via=remote)
                if browser_ui:
                    print(f"Clauz3 workspace ready. {_stop_hint()}", file=sys.stderr)
                    while service.poll() is None:
                        time.sleep(0.2)
                    raise StartError("workspace service exited")
                if unrestricted:
                    print(
                        "Debug mode: native agent tools can bypass clauz3 approval.",
                        file=sys.stderr,
                    )
                bridge_http_config: Path | None = None
                if bridge_outside_agent:
                    bridge, (bridge_url, bridge_token) = _start_http_bridge(
                        _session_bridge_command(
                            cwd, roots, skills_snapshot, protected_snapshot
                        ),
                        cwd=cwd,
                        env={**base_env, **runner_env},
                        log=Path(session_directory) / "bridge.log",
                    )
                    bridge_http_config = _write_http_bridge_config(
                        Path(session_directory), bridge_url, bridge_token
                    )
                # With the bridge outside, the agent needs none of the runner's
                # credentials: it reaches the bridge over HTTP.
                agent_env = {
                    **base_env,
                    **({} if bridge_http_config else runner_env),
                    **AGENT_ENV,
                }
                if workspace_edit and not use_acp:
                    # Fail closed: the tools Claude itself reports must be
                    # exactly its editor and the bridge's six, from the bridge
                    # the session uses.
                    try:
                        check_claude_tools(
                            _claude_command(
                                executable,
                                cwd=cwd,
                                roots=roots,
                                env=runner_env,
                                model=model,
                                prompt=None,
                                unrestricted=False,
                                skills_snapshot=skills_snapshot,
                                protected_snapshot=protected_snapshot,
                                workspace_edit_deny=deny,
                                bridge_http_config=bridge_http_config,
                            ),
                            cwd=cwd,
                            env=agent_env,
                            expected=[*CLAUDE_EDIT_TOOLS, *SESSION_TOOLS],
                        )
                    except ValueError as exc:
                        raise StartError(str(exc)) from exc
                if workspace_edit:
                    print(
                        "Workspace-edit session: the agent may edit project files "
                        "natively; protected paths are denied and checked before "
                        "every proof.",
                        file=sys.stderr,
                    )
                if _resume is None:
                    save_session(record)
                    if snapshot is not None:
                        save_protected_snapshot(record.session_id, snapshot.to_json())
                print(f"Clauz3 session: {record.session_id}", file=sys.stderr)
                harness = subprocess.Popen(
                    (
                        [
                            sys.executable,
                            "-P",
                            "-m",
                            "clauz3.sessions.terminal",
                            str(config_path),
                            record.session_id,
                            *(["--resume"] if _resume else []),
                        ]
                        if use_acp
                        else _claude_command(
                            executable,
                            cwd=cwd,
                            roots=roots,
                            env=runner_env,
                            model=model,
                            prompt=prompt,
                            unrestricted=unrestricted,
                            skills_snapshot=skills_snapshot,
                            session_id=record.session_id,
                            resume=_resume is not None,
                            protected_snapshot=protected_snapshot,
                            workspace_edit_deny=deny,
                            bridge_http_config=bridge_http_config,
                        )
                    ),
                    cwd=cwd,
                    env=agent_env,
                )
                while True:
                    if service.poll() is not None:
                        raise StartError("approval service exited; stopping the agent")
                    if bridge is not None and bridge.poll() is not None:
                        raise StartError("MCP bridge exited; stopping the agent")
                    try:
                        code = harness.wait(timeout=0.2)
                        return code if code >= 0 else 128 - code
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                _stop(harness)
                _stop(bridge)
                _stop(service)
                if saved_link is not None:
                    forget_link(saved_link)
                if service is not None:
                    print("Approval service stopped.", file=sys.stderr)
                if harness is not None:
                    print(
                        f"Resume with: clauz3 resume {record.session_id}",
                        file=sys.stderr,
                    )
    except KeyboardInterrupt:
        return 130
    except _Terminated:
        return 143
    finally:
        if relay is not None:
            # Startup failed before the relay began.
            for fd in relay:
                os.close(fd)


def pi_agent_dir() -> str:
    """Where Pi reads auth.json and settings.json."""
    return os.environ.get("PI_CODING_AGENT_DIR", str(Path.home() / ".pi/agent"))


def outside_path(project: Path, path: str) -> str:
    """``path`` without the entries that resolve inside ``project``.

    Programs found by name (git, node) must not be files the agent may edit;
    ``.`` and relative entries resolve against the project.

    >>> outside_path(Path("/p"), os.pathsep.join(["/usr/bin", ".", "/p/bin", "bin"]))
    '/usr/bin'
    """
    kept = [
        entry
        for entry in path.split(os.pathsep)
        if entry
        and not (project / os.path.expanduser(entry)).resolve().is_relative_to(project)
    ]
    return os.pathsep.join(kept)


def _check_runtime_outside(project: Path, executables: list[str]) -> None:
    """Refuse workspace edit when the agent could edit what runs Clauz3.

    The agent may edit anything unprotected inside the project, so Clauz3's
    own Python environment, its package and the agent runtime must live
    outside it (a project ``.venv`` would let a ``.pth`` file or a patched
    prover run before any check).

    >>> _check_runtime_outside(Path("/nonexistent-project"), ["/usr/bin/env"])
    >>> _check_runtime_outside(Path(sys.prefix).resolve(), [])
    Traceback (most recent call last):
    ...
    clauz3.sessions.launcher.StartError: --workspace-edit needs ...
    """
    import clauz3
    from clauz3.libraries.discovery import global_library_root

    home = Path.home()
    claude_config = os.environ.get("CLAUDE_CONFIG_DIR")
    candidates = [
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(sys.executable),
        Path(clauz3.__file__).parent,
        *map(Path, executables),
        # Everything Python may import from, here and in every subprocess.
        *(Path(entry) for entry in sys.path if entry),
        *(
            project / entry
            for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE")
            for entry in os.environ.get(name, "").split(os.pathsep)
            if entry
        ),
        # Temporary files (PATH is cleaned instead; see outside_path).
        Path(tempfile.gettempdir()),
        # Session records (their fingerprints guard resume) and Claude's own
        # configuration.
        global_library_root(),
        Path(claude_config) if claude_config else home / ".claude",
        home / ".claude.json",
    ]
    for candidate in candidates:
        real = candidate.resolve()
        if real.is_relative_to(project):
            raise StartError(
                "--workspace-edit needs Clauz3's Python environment, its import "
                "path (PYTHONPATH), its session store and the agent runtime and "
                f"configuration outside the project, but {real} is inside it: the "
                "agent could edit what checks it. Install clauz3 with "
                "`uv tool install clauz3` (or another environment outside the "
                "project), unset PYTHONPATH, and install the agent CLI outside "
                "the project."
            )


def _check_workspace_edit(*, agent: str, unrestricted: bool) -> None:
    """Refuse a workspace-edit start this agent or mode cannot confine.

    >>> _check_workspace_edit(agent="claude", unrestricted=False)
    >>> _check_workspace_edit(agent="claude", unrestricted=True)
    Traceback (most recent call last):
    ...
    clauz3.sessions.launcher.StartError: --workspace-edit and --unrestricted ...
    """
    if agent not in WORKSPACE_EDIT_AGENTS:
        raise StartError(
            f"--workspace-edit supports {', '.join(WORKSPACE_EDIT_AGENTS)}; "
            f"{agent} cannot be confined to the workspace yet. See "
            "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit"
        )
    if unrestricted:
        raise StartError(
            "--workspace-edit and --unrestricted are different tiers; choose one"
        )
    # The browser workspace arms each workspace-edit conversation when its
    # agent starts; --embedded hands the host the workspace-edit spec.


def _check_embedded(
    *,
    agent: str,
    approver_key_fd: int | None,
    unrestricted: bool,
    browser_ui: bool,
    prompt: str | None,
    model: str | None,
    remote: Literal["lan", "tailscale"] | None = None,
) -> None:
    """Refuse an embedded start that the host could not run restricted.

    >>> _check_embedded(agent="claude", approver_key_fd=3, unrestricted=False,
    ...     browser_ui=False, prompt=None, model=None)
    >>> _check_embedded(agent="codex", approver_key_fd=3, unrestricted=False,
    ...     browser_ui=False, prompt=None, model=None)
    Traceback (most recent call last):
    ...
    clauz3.sessions.launcher.StartError: --embedded supports claude only
    """
    if agent != "claude":
        raise StartError("--embedded supports claude only")
    if approver_key_fd is None:
        raise StartError(
            "--embedded needs --approver-key-fd: the host receives the session there"
        )
    if unrestricted or browser_ui:
        raise StartError("--embedded sessions are always restricted and have no UI")
    if prompt is not None:
        raise StartError("--embedded starts no agent: the host sends the prompt")
    if model is not None:
        raise StartError("--embedded starts no agent: the host picks the model")
    if remote:
        raise StartError(
            "--embedded hands approvals to the host; "
            "it cannot be combined with --remote"
        )


def resume_session(
    session_id: str,
    *,
    open_browser: bool = True,
    port: int = 0,
    prompt: str | None = None,
    approver_key_fd: int | None = None,
    bridge_outside_agent: bool = False,
) -> int:
    """Resume only a recorded selection, with a new supervised approval service.

    A session started with ``bridge_outside_agent`` resumes that way: the host
    stripped or sandboxed its agent, so the bridge must stay outside it.
    """
    record = load_session(session_id)
    previous = Path.cwd()
    try:
        os.chdir(record.cwd)
        return start_session(
            agent=record.agent,
            model=record.model,
            unrestricted=record.unrestricted,
            workspace_edit=record.workspace_edit,
            policy=Path(record.policy) if record.policy else None,
            skills_dirs=[Path(folder) for folder in record.skills_dirs],
            open_browser=open_browser,
            port=port,
            prompt=prompt,
            approver_key_fd=approver_key_fd,
            bridge_outside_agent=bridge_outside_agent or record.bridge_outside_agent,
            _resume=record,
        )
    finally:
        os.chdir(previous)
