"""The workspace-edit tier for Claude Code: native edits inside the project.

Claude gets exactly ``Read``, ``Edit`` and ``Write`` plus the six bridge tools
(``--tools`` is an exact allowlist), ``--restricted`` confines the file tools
to the project, and ``Edit(...)`` deny rules keep them off the protected paths
listed in :mod:`clauz3.sessions.protected`. That module's snapshot check is the
backstop that does not rely on these rules.

Startup fails closed: :func:`check_claude_tools` runs the same Claude command
in print mode against an API address that refuses connections, reads the
``init`` event in which Claude lists the tools it offers the model, and refuses
unless that list is exactly the expected set. No model request is made.
"""

import json
import os
import platform
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path

from clauz3.sessions.protected import (
    INSTRUCTION_FILES,
    MODULE_SUFFIXES,
    PROTECTED_DIRS,
    PROTECTED_FILES,
    git_paths,
)

#: Characters Claude's permission rules read as patterns in a path.
GLOB_CHARACTERS = "*?[]{}()!\\"

#: Claude's native editor: Edit requires the file to have been read first.
CLAUDE_EDIT_TOOLS = ("Read", "Edit", "Write")

#: Print-mode flags that make Claude report its tool surface as JSON.
PROBE_FLAGS = (
    "-p",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    "--no-session-persistence",
)
PROBE_TIMEOUT = 30.0

INSTRUCTIONS = (
    "Workspace-edit session: you may create and edit files inside the project "
    "folder with Read, Edit and Write. You cannot run commands or touch "
    "anything outside the project. Protected paths are off limits and denied: "
    ".clauz3/, cz3tools/, tools/, git metadata, agent configuration "
    "(.claude/, .agents/, AGENTS.md, CLAUDE.md, ...), build and CI files "
    "(Justfile, Makefile, pyproject.toml, .github/, ...) and top-level Python "
    "modules and package initializers. clauz3 run refuses every proof after "
    "a protected path changes. Every other effect must go through installed "
    "tools and clauz3 run."
)


PI_INSTRUCTIONS = (
    "Workspace-edit session: you may read, create and edit text files inside "
    "the project folder with read_file, write_file and edit_file. You cannot "
    "run commands or touch anything outside the project. Protected paths are "
    "refused: .clauz3/, cz3tools/, tools/, .git/, agent configuration "
    "(.pi/, .agents/, AGENTS.md, ...), build and CI files (Justfile, Makefile, "
    "pyproject.toml, .github/, ...) and top-level Python modules and package "
    "initializers. clauz3 run refuses every proof after a protected path "
    "changes. Every other effect must go through installed tools and clauz3 run."
)


def adapter_claude_binary(adapter: str) -> Path:
    """The Claude Code binary the ``claude-agent-acp`` adapter will run.

    The adapter runs ``$CLAUDE_CODE_EXECUTABLE`` or the native binary of its
    Agent SDK's platform package. The browser workspace pins the variable to
    this path, so the startup probe checks the binary the session then runs.
    """
    if pinned := os.environ.get("CLAUDE_CODE_EXECUTABLE"):
        return Path(pinned).resolve()
    root = Path(adapter).resolve().parent.parent
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(machine, machine)
    name = f"claude-agent-sdk-{sys.platform}-{arch}"
    names = [name, f"{name}-musl"] if sys.platform == "linux" else [name]
    # Nested under the adapter, or hoisted beside it by npm.
    for base in (root / "node_modules", root.parent.parent):
        for candidate in names:
            binary = base / "@anthropic-ai" / candidate / "claude"
            if binary.is_file():
                return binary
    raise ValueError(
        "Workspace edit could not find the Claude Code binary of the "
        f"claude-agent-acp adapter at {root}; reinstall the adapter."
    )


def case_insensitive(name: str) -> str:
    """A glob that matches ``name`` in any case, with glob characters escaped.

    >>> case_insensitive("Justfile")
    '[jJ][uU][sS][tT][fF][iI][lL][eE]'
    >>> case_insensitive("a*b.md")
    '[aA][*][bB].[mM][dD]'
    """
    return "".join(
        f"[{c.lower()}{c.upper()}]" if c.isalpha() else f"[{c}]" if c in "*?[]" else c
        for c in name
    )


def claude_deny_rules(project: Path, extra: Iterable[str] = ()) -> list[str]:
    """``Edit(...)`` deny rules for every protected path of ``project``.

    Edit rules cover all of Claude's file-editing tools. ``//`` makes a path
    absolute.

    >>> rules = claude_deny_rules(Path("/p"), ["policy.yaml"])
    >>> "Edit(//p/[jJ][uU][sS][tT][fF][iI][lL][eE])" in rules
    True
    >>> "Edit(//p/.[gG][iI][tT]/[hH][oO][oO][kK][sS]/**)" in rules
    True
    >>> "Edit(//p/*.[pP][yY])" in rules, "Edit(//p/*/__[iI][nN][iI][tT]__.*)" in rules
    (True, True)
    >>> "Edit(//p/[pP][oO][lL][iI][cC][yY].[yY][aA][mM][lL])" in rules
    True
    >>> claude_deny_rules(Path("/a[1]"))
    Traceback (most recent call last):
    ...
    ValueError: --workspace-edit cannot protect /a[1]: it contains ...
    """
    extra = list(extra)
    folders = list(PROTECTED_DIRS)
    # The hooks folder, and git configuration files ([include] targets).
    git = git_paths(project)
    files = list(PROTECTED_FILES)
    for path in [*extra, *git]:
        (folders if (project / path).is_dir() else files).append(path)
    for path in [project.as_posix(), *extra, *git]:
        if any(c in GLOB_CHARACTERS for c in path):
            raise ValueError(
                f"--workspace-edit cannot protect {path}: it contains one of "
                f"{GLOB_CHARACTERS}, which Claude's permission rules read as "
                "patterns. Move or rename the project folder (or that path)."
            )
    patterns: list[str] = []
    for folder in folders:
        if folder == ".":
            # core.hooksPath at the project root: every file may be a hook.
            patterns.append("**")
            continue
        glob = "/".join(case_insensitive(part) for part in folder.split("/"))
        patterns += [glob, f"{glob}/**"]
    for file in [".git", *files]:
        patterns.append("/".join(case_insensitive(part) for part in file.split("/")))
    patterns += [f"*{case_insensitive(suffix)}" for suffix in MODULE_SUFFIXES]
    # Hidden top-level modules, which a bare * does not match.
    patterns += [f".*{case_insensitive(suffix)}" for suffix in MODULE_SUFFIXES]
    patterns.append(f"*/{case_insensitive('__init__')}.*")
    # Bytecode caches of top-level modules and packages.
    cache = case_insensitive("__pycache__")
    patterns += [cache, f"{cache}/**", f"*/{cache}", f"*/{cache}/**"]
    # Agent instruction files at any depth.
    patterns += [f"**/{case_insensitive(name)}" for name in INSTRUCTION_FILES]
    root = project.as_posix().rstrip("/")
    return [f"Edit(/{root}/{pattern})" for pattern in dict.fromkeys(patterns)]


def check_claude_tools(
    command: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    expected: Iterable[str],
    timeout: float = PROBE_TIMEOUT,
) -> None:
    """Refuse unless Claude reports exactly ``expected`` as its tools.

    ``command`` is the session's own Claude command without a prompt or
    session ID. Raises :class:`ValueError` with the difference.
    """
    with socket.socket() as refusing:
        # Bound but never listening: Claude's model request is refused.
        refusing.bind(("127.0.0.1", 0))
        probe_env = {
            name: value
            for name, value in env.items()
            if not name.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))
        }
        probe_env["ANTHROPIC_BASE_URL"] = (
            f"http://127.0.0.1:{refusing.getsockname()[1]}"
        )
        probe_env["ANTHROPIC_API_KEY"] = "clauz3-tool-probe"
        init = _read_init([*command, *PROBE_FLAGS], cwd, probe_env, timeout)
    tools = init.get("tools")
    servers = init.get("mcp_servers")
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        raise ValueError("Claude's startup report has no tool list")
    want = set(expected)
    extra, missing = sorted(set(tools) - want), sorted(want - set(tools))
    if extra or missing:
        raise ValueError(
            "Claude's tool surface is not exactly the workspace-edit set; "
            "agent not started."
            + (f" Unexpected: {', '.join(extra)}." if extra else "")
            + (f" Missing: {', '.join(missing)}." if missing else "")
        )
    if (
        not isinstance(servers, list)
        or len(servers) != 1
        or [
            (server.get("name"), server.get("status"))
            for server in servers
            if isinstance(server, dict)
        ]
        != [("clauz3", "connected")]
    ):
        raise ValueError(
            "Claude must load only the connected clauz3 MCP server; "
            f"it reported {json.dumps(servers)}. Agent not started."
        )


def _read_init(
    command: list[str], cwd: Path, env: dict[str, str], timeout: float
) -> dict[str, object]:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    lines: queue.Queue[bytes] = queue.Queue()

    def read() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(b"")

    threading.Thread(target=read, daemon=True).start()
    try:
        assert process.stdin is not None
        message = {"type": "user", "message": {"role": "user", "content": "probe"}}
        # A probe that exits at once is reported below, from its output.
        with suppress(BrokenPipeError):
            process.stdin.write(json.dumps(message).encode() + b"\n")
            process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                # A probe that keeps printing other lines must not hang start.
                raise ValueError(
                    "Claude did not report its tools in time; agent not started"
                )
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                raise ValueError(
                    "Claude did not report its tools in time; agent not started"
                ) from None
            if not line:
                raise ValueError(
                    "Claude exited before reporting its tools; agent not started"
                )
            with suppress(ValueError):
                event = json.loads(line)
                if (
                    isinstance(event, dict)
                    and event.get("type") == "system"
                    and event.get("subtype") == "init"
                ):
                    return event
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        # Then whatever Claude started (the bridge) in its process group; the
        # leader is reaped first, since a zombie leader makes killpg fail.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
