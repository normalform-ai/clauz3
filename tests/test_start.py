"""Launcher lifecycle and real MCP → runner → signed approval integration."""

import contextlib
import doctest
import errno
import json
import os
import queue
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

import pytest

from clauz3.cli import main
from clauz3.libraries.discovery import installed_domains
from clauz3.sessions import launcher, tools

EMAIL = Path(__file__).resolve().parents[1] / "examples/email"


@pytest.fixture(autouse=True)
def session_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "clauz3-home"))


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Install the example into a path containing spaces to exercise argv handling.
    folder = tmp_path / "my project"
    folder.mkdir()
    assert main(["install", str(EMAIL), "--into", str(folder)]) == 0
    monkeypatch.chdir(folder)
    return folder


def fake_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    *,
    version: str = "2.1.283 (Claude Code)",
) -> None:
    script = tmp_path / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1:] == ['--version']:\n"
        f"    print({version!r})\n"
        "    raise SystemExit(0)\n" + body
    )
    script.chmod(0o700)
    monkeypatch.setattr(
        "clauz3.sessions.launcher.shutil.which", lambda name: str(script)
    )


@pytest.mark.parametrize("resume", [False, True])
def test_command_has_only_session_tools(tmp_path: Path, resume: bool) -> None:
    command = launcher._claude_command(
        "/agent/claude",
        cwd=tmp_path,
        roots=[tmp_path / "cz3tools/email/trusted"],
        env={"CLAUZ3_APPROVAL_TOKEN": "submission"},
        model="test-model",
        prompt="--dangerously-skip-permissions",
        unrestricted=False,
        session_id="session-id",
        resume=resume,
    )
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in command
    assert "--disable-slash-commands" not in command
    assert "--restricted" in command
    instructions = command[command.index("--append-system-prompt") + 1]
    assert "inspect the session bridge with /mcp" in instructions
    assert command[command.index("--resume" if resume else "--session-id") + 1] == (
        "session-id"
    )
    assert "--no-chrome" in command
    assert set(command[command.index("--allowedTools") + 1].split(",")) == {
        "mcp__clauz3__run",
        "mcp__clauz3__tools",
        "mcp__clauz3__libraries",
        "mcp__clauz3__status",
        "mcp__clauz3__list_skills",
        "mcp__clauz3__read_skill",
    }
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["disableAllHooks"] is True
    assert settings["disableClaudeAiConnectors"] is True
    assert settings["disableBundledSkills"] is True
    assert settings["disableSkillShellExecution"] is True
    assert settings["syncClaudeAiSkills"] is False
    assert settings["syncClaudeAiPlugins"] is False
    assert settings["enabledPlugins"] == {}
    assert settings["skillOverrides"] == {"doctor": "off"}
    assert command[-2:] == ["--", "--dangerously-skip-permissions"]
    config = json.loads(command[command.index("--mcp-config") + 1])
    assert set(config["mcpServers"]) == {"clauz3"}
    bridge = config["mcpServers"]["clauz3"]
    assert bridge["command"] == sys.executable
    assert bridge["args"] == [
        "-P",
        "-m",
        "clauz3.sessions.tools",
        str(tmp_path),
        str(tmp_path / "cz3tools/email/trusted"),
    ]


def test_start_real_service_and_bridge(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in (
        "CLAUZ3_APPROVAL_SIGNING_KEY",
        "CLAUZ3_APPROVAL_DECISION_TOKEN",
        "CLAUZ3_APPROVAL_SERVICE",
        "CLAUZ3_APPROVAL_TOKEN",
        "CLAUZ3_APPROVAL_VERIFY_KEY",
        "CLAUZ3_APPROVAL_URL",
        "CLAUZ3_APPROVAL_RECEIPT",
        "CLAUZ3_UI_CONFIG",
        "CLAUZ3_RUN_STATUS_FILE",
        "CLAUZ3_SESSION_LIFETIME_SOCKET",
        "CLAUZ3_DOT_DECISION_TOKEN",
    ):
        monkeypatch.setenv(name, "stale-secret")
    monkeypatch.setenv("TEST_CASE", str(EMAIL / "cases/only_bob_pass.py"))
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    # A package in the working directory must not shadow the installed launcher.
    (project / "clauz3.py").write_text("raise RuntimeError('shadowed')\n")
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import json, os, sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from clauz3.mcp import MCPClient

assert "CLAUZ3_APPROVAL_SIGNING_KEY" not in os.environ
assert "CLAUZ3_APPROVAL_DECISION_TOKEN" not in os.environ
assert "CLAUZ3_APPROVAL_URL" not in os.environ
assert "CLAUZ3_APPROVAL_RECEIPT" not in os.environ
assert "CLAUZ3_UI_CONFIG" not in os.environ
assert "CLAUZ3_RUN_STATUS_FILE" not in os.environ
assert "CLAUZ3_SESSION_LIFETIME_SOCKET" not in os.environ
assert "CLAUZ3_DOT_DECISION_TOKEN" not in os.environ
assert os.environ["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
assert not any(v == "stale-secret" for k, v in os.environ.items()
               if k.startswith("CLAUZ3_APPROVAL"))
config = json.loads(sys.argv[sys.argv.index("--mcp-config") + 1])
bridge = config["mcpServers"]["clauz3"]
assert set(bridge["env"]) == {
    "CLAUZ3_APPROVAL_SERVICE", "CLAUZ3_APPROVAL_TOKEN", "CLAUZ3_APPROVAL_VERIFY_KEY",
    "CLAUZ3_PROOF_TIMEOUT_SECONDS",
}
assert bridge["env"]["CLAUZ3_PROOF_TIMEOUT_SECONDS"] == "20"
url = os.environ["CLAUZ3_APPROVAL_SERVICE"]
assert json.load(urlopen(url + "/health")) == {"ok": True}
# A submission credential cannot inspect the approver UI.
try:
    urlopen(Request(url + "/ui", headers={
        "Authorization": "Bearer " + os.environ["CLAUZ3_APPROVAL_TOKEN"]
    }))
except HTTPError as exc:
    assert exc.code == 401
else:
    raise AssertionError("submission token granted approver access")
with MCPClient(command=bridge["command"], args=bridge["args"],
               env={**os.environ, **bridge["env"]}) as client:
    definitions = client.list_tools()
    assert {t["name"] for t in definitions} == {
        "run", "tools", "libraries", "status", "list_skills", "read_skill"
    }
    available = client.call("libraries", query="autolabs")
    assert "gh:normalform-ai/clauz3-tools-autolabs" in available
    assert "gh:normalform-ai/clauz3-tools-assistant" not in available
    assert "clauz3 install" in available
    assert not Path(".clauz3/cz3tools/filesystem").exists()
    run_schema = next(t for t in definitions if t["name"] == "run")["input_schema"]
    assert set(run_schema["properties"]) == {"source"}
    catalog = client.call("tools", query="send_email")
    assert ".clauz3/cz3tools/email/trusted/effects.py" in catalog
    assert "send_email" in catalog
    assert client.call("tools", query="/etc/passwd") == "No installed tools match."
    source = Path(os.environ["TEST_CASE"]).read_text()
    shadowed = client.call("run", source=source)
    assert "exit code: 2" in shadowed, shadowed
    assert "executed:" not in shadowed, shadowed
    Path("clauz3.py").unlink()
    approved = client.call("run", source=source)
    assert "exit code: 0" in approved, approved
    assert "approval: auto_approved receipt=clz2." in approved, approved
    denied = client.call(
        "run", source=source.replace("bob@example.com", "ceo@example.com")
    )
    assert "exit code: 3" in denied, denied
    assert "approval: auto_rejected" in denied, denied
    assert "executed:" not in denied, denied
    bad = source.replace('send_email("bob@example.com"', 'send_email("eve@example.com"')
    failed = client.call("run", source=bad)
    assert "exit code: 1" in failed, failed
    assert "approval:" not in failed, failed
    refused = client.call(
        "run", source="import os\\ndef main(): os.system('touch escaped')"
    )
    assert "executed:" not in refused, refused
    assert not Path("escaped").exists()
Path("session-result.json").write_text(json.dumps({"url": url, "approved": approved}))
sys.exit(7)
""",
    )
    assert (
        main(
            [
                "start",
                "claude",
                "--no-browser",
                "--policy",
                str(EMAIL / "approval-policy.json"),
            ]
        )
        == 7
    )
    result = json.loads((project / "session-result.json").read_text())
    with pytest.raises((URLError, OSError)):
        urlopen(result["url"] + "/health", timeout=0.5)
    assert "stale-secret" not in capsys.readouterr().err
    assert not (project / ".claude").exists()
    # Only the installed library: start writes no project configuration.
    assert sorted(p.name for p in (project / ".clauz3").iterdir()) == [
        ".gitignore",
        "cz3tools",
    ]


def test_bridge_outside_agent_serves_the_tools_over_loopback_http(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bridge, and the workers that run approved programs, are clauz3's
    children; the agent gets an HTTP entry with a bearer token, and none of
    the runner's credentials, so a host may strip or sandbox the agent."""
    monkeypatch.setenv("TEST_CASE", str(EMAIL / "cases/only_bob_pass.py"))
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import asyncio, json, os, sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

assert not any(k.startswith("CLAUZ3_APPROVAL") for k in os.environ), sorted(os.environ)
assert "CLAUZ3_BRIDGE_TOKEN" not in os.environ
import stat
config_file = Path(sys.argv[sys.argv.index("--mcp-config") + 1])
# The bearer token is in a file only this user can read, never in argv.
assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
assert not any("Bearer" in arg for arg in sys.argv)
config = json.loads(config_file.read_text())
bridge = config["mcpServers"]["clauz3"]
assert set(bridge) == {"type", "url", "headers"}, bridge
assert bridge["type"] == "http" and bridge["url"].startswith("http://127.0.0.1:")
try:
    urlopen(Request(bridge["url"], data=b"{}",
                    headers={"Content-Type": "application/json"}))
except HTTPError as exc:
    assert exc.code == 401
else:
    raise AssertionError("the bridge answered without its bearer token")

async def session():
    url, headers = bridge["url"], bridge["headers"]
    async with streamablehttp_client(url, headers=headers) as (r, w, _):
        async with ClientSession(r, w) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            source = Path(os.environ["TEST_CASE"]).read_text()
            result = await client.call_tool("run", {"source": source})
            return names, result.content[0].text

names, approved = asyncio.run(session())
assert names == {"run", "tools", "libraries", "status", "list_skills", "read_skill"}
assert "exit code: 0" in approved, approved
assert "approval: auto_approved receipt=clz2." in approved, approved
sys.exit(7)
""",
    )
    assert (
        main(
            [
                "start",
                "claude",
                "--no-browser",
                "--bridge-outside-agent",
                "--policy",
                str(EMAIL / "approval-policy.json"),
            ]
        )
        == 7
    )


def test_a_bridge_outside_agent_session_resumes_with_the_bridge_outside(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``clauz3 resume`` must not move the bridge, and the runner's
    credentials, back into an agent the host stripped or sandboxed."""
    # A stale token in the launching shell reaches no session process.
    monkeypatch.setenv("CLAUZ3_BRIDGE_TOKEN", "stale")
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import json, os, sys
from pathlib import Path
args = sys.argv
config = json.loads(Path(args[args.index('--mcp-config') + 1]).read_text())
config = config['mcpServers']['clauz3']
result = {
 'id': args[args.index('--resume' if '--resume' in args else '--session-id') + 1],
 'type': config.get('type'),
 'runner_env': sorted(k for k in os.environ if k.startswith('CLAUZ3_APPROVAL')),
 'stale_token': 'CLAUZ3_BRIDGE_TOKEN' in os.environ,
}
Path('launch-result.json').write_text(json.dumps(result))
""",
    )
    assert main(["start", "claude", "--no-browser", "--bridge-outside-agent"]) == 0
    initial = json.loads((project / "launch-result.json").read_text())
    assert main(["resume", initial["id"], "--no-browser"]) == 0
    resumed = json.loads((project / "launch-result.json").read_text())
    for result in (initial, resumed):
        assert result["type"] == "http"
        assert result["runner_env"] == []
        assert result["stale_token"] is False


def test_a_stale_bridge_token_never_reaches_a_stdio_session(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUZ3_BRIDGE_TOKEN", "stale")
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import json, os, sys
config = json.loads(sys.argv[sys.argv.index('--mcp-config') + 1])
bridge = config['mcpServers']['clauz3']
assert 'CLAUZ3_BRIDGE_TOKEN' not in os.environ
assert 'CLAUZ3_BRIDGE_TOKEN' not in bridge['env']
sys.exit(7)
""",
    )
    assert main(["start", "claude", "--no-browser"]) == 7


def test_the_session_stops_when_the_outside_bridge_exits(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dead bridge leaves the agent with no tools; stop rather than carry on."""

    def dead_bridge(
        command: list[str], *, cwd: Path, env: dict[str, str], log: Path
    ) -> tuple[subprocess.Popen[bytes], tuple[str, str]]:
        bridge = subprocess.Popen([sys.executable, "-c", "pass"])
        bridge.wait()
        return bridge, ("http://127.0.0.1:9/mcp", "token")

    monkeypatch.setattr(launcher, "_start_http_bridge", dead_bridge)
    fake_agent(tmp_path, monkeypatch, "import time\ntime.sleep(30)\n")
    started = time.monotonic()
    assert main(["start", "claude", "--no-browser", "--bridge-outside-agent"]) == 2
    assert time.monotonic() - started < 25
    assert "MCP bridge exited; stopping the agent" in capsys.readouterr().err


def test_a_bridge_that_cannot_serve_never_gets_an_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launcher waits for the bridge to answer (401) before starting the
    agent, and a bridge that dies first is reported with its last line."""
    failing = [sys.executable, "-c", "raise OSError('bad fd')"]
    with pytest.raises(launcher.StartError, match="bad fd"):
        launcher._start_http_bridge(
            failing, cwd=tmp_path, env=dict(os.environ), log=tmp_path / "bridge.log"
        )


def test_bridge_outside_agent_is_for_terminal_claude_only() -> None:
    with pytest.raises(launcher.StartError, match="terminal claude session only"):
        launcher.start_session(agent="codex", bridge_outside_agent=True)


def test_missing_agent_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("clauz3.sessions.launcher.shutil.which", lambda name: None)
    with pytest.raises(launcher.StartError, match="not on PATH"):
        launcher.start_session(agent="claude")
    monkeypatch.setattr(
        "clauz3.sessions.launcher.shutil.which", lambda name: "/unused/claude"
    )
    with pytest.raises(launcher.StartError, match="no installed tools"):
        launcher.start_session(agent="claude")
    assert main(["start", "claude", "--port", "65536"]) == 2
    assert main(["start", "codex"]) == 2  # Explicit unrestricted opt-in required.


@pytest.mark.parametrize(
    "version, accepted",
    [
        ("2.1.283 (Claude Code)", True),
        ("2.1.284 (Claude Code)", True),
        ("2.2.0 (Claude Code)", True),
        ("2.1.282 (Claude Code)", False),
        ("2.1.99 (Claude Code)", False),
        ("2.1.283-beta (Claude Code)", False),
        ("unrecognized version", False),
    ],
)
def test_claude_version_check(tmp_path: Path, version: str, accepted: bool) -> None:
    executable = tmp_path / "claude"
    executable.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "assert sys.argv[1:] == ['--version']\n"
        f"print({version!r})\n"
    )
    executable.chmod(0o700)
    if accepted:
        launcher._check_claude_version(str(executable))
    else:
        with pytest.raises(launcher.StartError, match="2.1.283 or newer"):
            launcher._check_claude_version(str(executable))


@pytest.mark.parametrize("failure", ["timeout", "missing", "nonzero"])
def test_claude_version_probe_fails_closed(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def fail(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired("claude --version", 15)
        if failure == "missing":
            raise FileNotFoundError("claude disappeared")
        return subprocess.CompletedProcess([], 1, "2.1.283 (Claude Code)", "")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(launcher.StartError, match="2.1.283 or newer"):
        launcher._check_claude_version("claude")


def test_old_claude_refused_before_starting_service(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    executable = tmp_path / "claude"
    executable.write_text(
        executable.read_text().replace("2.1.283 (Claude Code)", "2.1.282 (Claude Code)")
    )
    assert main(["start", "claude", "--no-browser"]) == 2
    output = capsys.readouterr().err
    assert "Update Claude Code" in output
    assert "Approval service:" not in output
    assert not (tmp_path / "clauz3-home/sessions").exists()


@pytest.mark.parametrize(
    "probe, message",
    [
        (
            "raise ImportError('FastMCP is unavailable in MCP SDK 2')",
            "FastMCP is unavailable",
        ),
        ("print('not JSON')", "invalid output"),
        ("print('[\"tools\"]')", "missing the expected session tools"),
        ("print('[1, \"tools\"]')", "missing the expected session tools"),
    ],
)
def test_broken_bridge_refuses_to_start_agent(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    probe: str,
    message: str,
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    monkeypatch.setattr(
        launcher, "_bridge_command", lambda cwd, roots: [sys.executable, "-c", probe]
    )
    assert main(["start", "claude", "--no-browser"]) == 2
    error = capsys.readouterr().err
    assert message in error
    assert "Approval service:" not in error


def test_bridge_probe_timeout_does_not_launch_agent(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    # Exercise the bridge deadline, independently of the CLI version probe.
    monkeypatch.setattr(
        launcher, "_check_claude_version", lambda executable, required=None: None
    )
    monkeypatch.setattr(launcher, "STARTUP_TIMEOUT", 0.1)
    monkeypatch.setattr(
        launcher,
        "_bridge_command",
        lambda cwd, roots: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    assert main(["start", "claude", "--no-browser"]) == 2
    assert "MCP bridge startup check timed out" in capsys.readouterr().err


def test_session_bridge_receives_nested_domain(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An org-namespaced install reaches the session bridge as a trusted root."""
    nested = project / ".clauz3/cz3tools/acme/lims/trusted"
    nested.mkdir(parents=True)
    (nested / "effects.py").write_text(
        "import clauz3\n\n\n@clauz3.trusted\ndef pipette(plate: str) -> None:\n"
        "    pass\n"
    )
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    seen: list[list[Path]] = []

    def bridge(cwd: Path, roots: list[Path]) -> list[str]:
        seen.append(roots)
        return [sys.executable, "-c", "print('not JSON')"]

    monkeypatch.setattr(launcher, "_bridge_command", bridge)
    assert main(["start", "claude", "--no-browser"]) == 2
    assert seen == [
        [
            project.resolve() / ".clauz3/cz3tools/acme/lims/trusted",
            project.resolve() / ".clauz3/cz3tools/email/trusted",
        ]
    ]


@pytest.mark.parametrize("choice", ["1", "4"])
def test_start_first_run_chooser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "store"))
    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: choice)
    assert main(["start", "claude", "--no-browser"]) == 0
    assert installed_domains(tmp_path) == ({"filesystem"} if choice == "1" else set())


def test_start_cancel_does_not_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "q")
    assert main(["start", "claude", "--no-browser"]) == 0
    assert not (tmp_path / ".clauz3").exists()


def test_occupied_port_does_not_launch_agent(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        assert (
            main(
                [
                    "start",
                    "claude",
                    "--no-browser",
                    "--port",
                    str(listener.getsockname()[1]),
                ]
            )
            == 2
        )


@pytest.mark.parametrize(
    "signum, expected", [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
def test_interrupt_cleans_up(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signum: int,
    expected: int,
) -> None:
    fake_agent(
        tmp_path,
        monkeypatch,
        f"""
import os, signal, time
os.kill(os.getppid(), {signum})
time.sleep(30)
""",
    )
    processes: list[subprocess.Popen[bytes]] = []
    original = subprocess.Popen

    def record(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr("clauz3.sessions.launcher.subprocess.Popen", record)
    assert main(["start", "claude", "--no-browser"]) == expected
    assert len(processes) == 4  # version/bridge probes, approval service, agent
    assert all(p.poll() is not None for p in processes)


def test_readiness_failure_cleans_up(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')\n")
    processes: list[subprocess.Popen[bytes]] = []

    def fail(process: subprocess.Popen[bytes], url: str) -> None:
        processes.append(process)
        raise launcher.StartError("readiness failed")

    monkeypatch.setattr(launcher, "_wait_ready", fail)
    assert main(["start", "claude", "--no-browser"]) == 2
    assert processes[0].poll() is not None


def test_unrestricted_is_explicit() -> None:
    command = launcher._claude_command(
        "claude",
        cwd=Path.cwd(),
        roots=[],
        env={},
        model=None,
        prompt=None,
        unrestricted=True,
    )
    assert "--tools" not in command
    assert "--restricted" not in command
    assert "--disable-slash-commands" not in command
    assert command[command.index("--permission-mode") + 1] == "default"
    assert "--dangerously-skip-permissions" not in command
    assert (
        "you may also use native tools directly"
        in command[command.index("--append-system-prompt") + 1]
    )


def test_service_death_stops_agent(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agent(tmp_path, monkeypatch, "import time\ntime.sleep(30)\n")
    processes: list[subprocess.Popen[bytes]] = []
    original = subprocess.Popen
    ready = launcher._wait_ready

    def record(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    def die(process: subprocess.Popen[bytes], url: str) -> None:
        ready(process, url)
        process.terminate()
        process.wait(timeout=5)

    monkeypatch.setattr("clauz3.sessions.launcher.subprocess.Popen", record)
    monkeypatch.setattr(launcher, "_wait_ready", die)
    assert main(["start", "claude", "--no-browser"]) == 2
    assert len(processes) == 4  # version/bridge probes, approval service, agent
    assert all(p.poll() is not None for p in processes)


def test_browser_failure_still_launches(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")

    def fail(url: str) -> bool:
        assert "/ui/login?key=" in url
        return False

    monkeypatch.setattr("clauz3.approvals.login_links.open_in_browser", fail)
    assert main(["start", "claude"]) == 0
    captured = capsys.readouterr()
    assert "run `clauz3 login-url` to open it" in captured.err
    assert "key=" not in captured.out + captured.err


@pytest.mark.parametrize(
    "args", [["start", "claude"], ["start", "claude", "--no-browser"]]
)
def test_launch_never_prints_the_approver_key(
    args: list[str],
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.approvals.login_links import login_links_dir

    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")
    keys: list[str] = []

    def saved_key() -> str:
        [path] = login_links_dir().glob("*.url")
        return path.read_text().strip().partition("key=")[2]

    def opened(url: str) -> bool:
        keys.append(url.partition("key=")[2])
        return True

    monkeypatch.setattr("clauz3.approvals.login_links.open_in_browser", opened)
    monkeypatch.setattr(
        "clauz3.sessions.launcher.forget_link", lambda url: keys.append(saved_key())
    )
    assert main(args) == 0
    [key, *_] = keys
    assert len(key) > 20
    captured = capsys.readouterr()
    assert key not in captured.out + captured.err
    assert "key=" not in captured.out + captured.err
    assert "clauz3 login-url" in captured.err


def test_launch_saves_private_login_link_until_it_stops(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import stat

    from clauz3.approvals.login_links import login_links_dir, login_url

    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")
    saved: list[tuple[str, str, int, int]] = []

    def opened(url: str) -> bool:
        # The browser opens only after the link is saved for `clauz3 login-url`.
        port = url.split(":")[2].split("/")[0]
        path = login_links_dir() / f"{port}.url"
        saved.append(
            (
                url,
                login_url(),
                stat.S_IMODE(path.stat().st_mode),
                stat.S_IMODE(path.parent.stat().st_mode),
            )
        )
        return True

    monkeypatch.setattr("clauz3.approvals.login_links.open_in_browser", opened)
    assert main(["start", "claude"]) == 0
    [(url, kept, file_mode, directory_mode)] = saved
    assert kept == url
    assert (file_mode, directory_mode) == (0o600, 0o700)
    assert list(login_links_dir().iterdir()) == []
    err = capsys.readouterr().err
    assert "Signed out later? Run `clauz3 login-url`." in err
    assert url not in err


@pytest.mark.parametrize("browser", [False, True])
def test_launch_needs_a_way_to_deliver_the_key(
    browser: bool,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")

    def refuse(url: str) -> Path:
        raise PermissionError(13, "Permission denied", "/store/login")

    monkeypatch.setattr("clauz3.approvals.login_links.save_login_url", refuse)
    monkeypatch.setattr(
        "clauz3.approvals.login_links.open_in_browser", lambda url: True
    )
    assert main(["start", "claude", *([] if browser else ["--no-browser"])]) == (
        0 if browser else 2
    )
    err = capsys.readouterr().err
    warnings = [line for line in err.splitlines() if line.startswith("warning: could")]
    assert warnings == [
        "warning: could not save the sign-in link for `clauz3 login-url`: "
        "[Errno 13] Permission denied: '/store/login'"
    ]
    assert "key=" not in err
    if not browser:
        assert "error: could not open a browser or save the approver sign-in" in err


def test_launch_hands_the_key_to_the_host(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.approvals.login_links import login_links_dir

    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")
    read, write = os.pipe()
    results: list[dict[str, str]] = []

    def check_while_running(record: object) -> None:
        # The host can sign in with the handed-off key while the server runs.
        with os.fdopen(read) as stream:
            handed = json.loads(stream.read())
        browser = build_opener(HTTPCookieProcessor(CookieJar()))
        with browser.open(handed["login_url"], timeout=2) as login:
            assert login.url.endswith("/ui")
        results.append(handed)

    monkeypatch.setattr("clauz3.sessions.launcher.save_session", check_while_running)
    assert (
        main(["start", "claude", "--no-browser", "--approver-key-fd", str(write)]) == 0
    )
    [handed] = results
    assert handed["login_url"] == f"{handed['origin']}/ui/login?key={handed['key']}"
    assert not login_links_dir().exists() or not list(login_links_dir().iterdir())
    captured = capsys.readouterr()
    assert handed["key"] not in captured.out + captured.err
    assert "handed to the host process" in captured.err


@pytest.mark.parametrize("fd", ["1", "2", "999"])
def test_launch_refuses_an_unsafe_key_fd(
    fd: str,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(tmp_path, monkeypatch, "import sys\nsys.exit(0)\n")

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("started a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert main(["start", "claude", "--approver-key-fd", fd]) == 2
    assert capsys.readouterr().err.startswith("error: --approver-key-fd ")


def test_default_session_accepts_browser_approval(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_CASE", str(EMAIL / "cases/only_bob_pass.py"))
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    # Upper bounds only; a passing run returns in a few seconds. The subprocess
    # must outlast interpreter start-up, the proof and the approval wait, which
    # together exceeded the old 15s on a loaded machine.
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import os, subprocess, sys
from pathlib import Path
result = subprocess.run(
    [sys.executable, "-P", "-m", "clauz3", "run", "-", "--approval-timeout", "60"],
    input=Path(os.environ["TEST_CASE"]).read_text(), text=True, capture_output=True,
    timeout=120,
)
assert result.returncode == 0, result.stdout + result.stderr
assert "approval: approved_once receipt=clz2." in result.stdout, result.stdout
""",
    )

    def approve(url: str) -> None:
        browser = build_opener(HTTPCookieProcessor(CookieJar()))
        with browser.open(url, timeout=2) as login:
            assert login.status == 200
            assert login.url.endswith("/ui")
        base = url.split("/ui/login")[0]
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with browser.open(base + "/requests", timeout=2) as response:
                requests = json.load(response)
            if requests:
                request_id = requests[0]["request_id"]
                request = Request(
                    f"{base}/requests/{request_id}/decision",
                    data=json.dumps({"decision": "approved_once"}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                with browser.open(request, timeout=2) as response:
                    assert json.load(response)["decision"] == "approved_once"
                return
            time.sleep(0.05)
        raise AssertionError("no approval request received")

    with ThreadPoolExecutor(max_workers=1) as executor:
        approvals: list[Future[None]] = []

        def open_browser(url: str) -> bool:
            approvals.append(executor.submit(approve, url))
            return True

        monkeypatch.setattr(
            "clauz3.approvals.login_links.open_in_browser", open_browser
        )
        assert main(["start", "claude"]) == 0
        assert len(approvals) == 1
        approvals[0].result(timeout=1)


def test_resume_recreates_service_and_preserves_selection(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.sessions.records import load_session

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "SKILL.md").write_text(
        "---\ndescription: Help with email\n---\nUseful text"
    )
    fake_agent(
        tmp_path,
        monkeypatch,
        """
import json, os, sys
from pathlib import Path
from clauz3.mcp import MCPClient
args = sys.argv
config = json.loads(args[args.index('--mcp-config') + 1])['mcpServers']['clauz3']
with MCPClient(command=config['command'], args=config['args'],
               env={**os.environ, **config['env']}) as client:
    assert len(client.list_tools()) == 6
    assert 'Help with email' in json.dumps(client.call('list_skills'))
result = {
 'id': args[args.index('--resume' if '--resume' in args else '--session-id') + 1],
 'resumed': '--resume' in args,
 'token': os.environ['CLAUZ3_APPROVAL_TOKEN'],
 'verify': os.environ['CLAUZ3_APPROVAL_VERIFY_KEY'],
 'url': os.environ['CLAUZ3_APPROVAL_SERVICE'],
}
Path('launch-result.json').write_text(json.dumps(result))
""",
    )
    assert main(["start", "claude", "--no-browser", "--skills-dir", str(docs)]) == 0
    initial = json.loads((project / "launch-result.json").read_text())
    assert initial["resumed"] is False
    record = load_session(initial["id"])
    assert record.cwd == str(project.resolve())
    metadata = (tmp_path / "clauz3-home/sessions" / f"{initial['id']}.json").read_text()
    assert initial["token"] not in metadata
    assert initial["verify"] not in metadata
    assert initial["url"] not in metadata
    monkeypatch.chdir(tmp_path)
    assert main(["resume", initial["id"], "--no-browser"]) == 0
    assert Path.cwd() == tmp_path
    resumed = json.loads((project / "launch-result.json").read_text())
    assert resumed["id"] == initial["id"]
    assert resumed["resumed"] is True
    assert resumed["token"] != initial["token"]
    assert resumed["verify"] != initial["verify"]
    for result in (initial, resumed):
        with pytest.raises((URLError, OSError)):
            urlopen(result["url"] + "/health", timeout=0.5)
    output = capsys.readouterr().err
    assert output.count("Approval service stopped.") == 2
    assert f"clauz3 resume {initial['id']}" in output


@pytest.mark.parametrize(
    "changed", ["libraries", "policy", "policy facts", "skill documents"]
)
def test_resume_refuses_changed_selection(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "SKILL.md").write_text("Original")
    policy = tmp_path / "policy.rules"
    policy.write_text('use t = m.\nfacts c(str) from "c.csv" with header.\n')
    facts = tmp_path / "c.csv"
    facts.write_text("address\nbob@example.com\n")
    fake_agent(tmp_path, monkeypatch, "pass\n")
    assert (
        main(
            [
                "start",
                "claude",
                "--no-browser",
                "--policy",
                str(policy),
                "--skills-dir",
                str(docs),
            ]
        )
        == 0
    )
    session_id = next((tmp_path / "clauz3-home/sessions").glob("*.json")).stem
    if changed == "libraries":
        (project / ".clauz3/cz3tools/email/trusted/extra.py").write_text("# added\n")
    elif changed == "policy":
        policy.write_text(policy.read_text() + "% edited\n")
    elif changed == "policy facts":
        facts.write_text(facts.read_text() + "ann@example.com\n")
    else:
        (docs / "SKILL.md").write_text("Replaced")
    capsys.readouterr()
    assert main(["resume", session_id, "--no-browser"]) == 2
    error = capsys.readouterr().err
    assert changed in error and "changed" in error
    assert "Approval service:" not in error


def test_resume_metadata_and_lease_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from uuid import uuid4

    from clauz3.sessions.records import session_lease

    assert main(["resume", "../../outside"]) == 2
    session_id = str(uuid4())
    assert main(["resume", session_id]) == 2
    assert "unknown clauz3 session" in capsys.readouterr().err
    with (
        session_lease(session_id),
        pytest.raises(ValueError, match="already running"),
        session_lease(session_id),
    ):
        pytest.fail("duplicate session acquired lease")
    record = tmp_path / "clauz3-home/sessions" / f"{session_id}.json"
    record.write_text('{"version": 1, "agent": "arbitrary-command"}')
    assert main(["resume", session_id]) == 2
    assert "metadata" in capsys.readouterr().err


def test_resume_fingerprint_tracks_linked_root_sources(tmp_path: Path) -> None:
    from clauz3.sessions.records import selection_fingerprints

    project = tmp_path / "project"
    domain = project / "cz3tools/example"
    domain.mkdir(parents=True)
    target = project / "selected-source"
    target.mkdir()
    source = target / "effects.py"
    source.write_text("# original")
    root = domain / "trusted"
    root.symlink_to(target, target_is_directory=True)
    before = selection_fingerprints(project, [root], None, ())
    source.write_text("# changed")
    assert selection_fingerprints(project, [root], None, ()) != before
    outside = tmp_path / "external"
    outside.mkdir()
    root.unlink()
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="root escapes project"):
        selection_fingerprints(project, [root], None, ())


def test_empty_skill_selection_warns_and_still_starts(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    docs = tmp_path / "empty-skills"
    docs.mkdir()
    fake_agent(tmp_path, monkeypatch, "raise SystemExit(0)")
    assert main(["start", "claude", "--no-browser", "--skills-dir", str(docs)]) == 0
    output = capsys.readouterr().err
    assert "Selected skill documents: 0" in output
    assert "Warning: no SKILL.md documents found" in output
    assert "Approval service stopped." in output


@pytest.mark.parametrize("problem", ["outside", "dangling", "unreadable"])
def test_start_refuses_unfingerprintable_python_outside_trusted_root(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
) -> None:
    fake_agent(tmp_path, monkeypatch, "raise AssertionError('must not launch')")
    notes = project / ".clauz3/cz3tools/notes.py"
    if problem == "outside":
        outside = tmp_path / "outside.py"
        outside.write_text("# external")
        notes.symlink_to(outside)
    elif problem == "dangling":
        notes.symlink_to(project / "missing.py")
    else:
        notes.write_text("# unreadable")
        read_bytes = Path.read_bytes

        def refuse_notes(path: Path) -> bytes:
            if path == notes:
                raise PermissionError(f"Permission denied: {path}")
            return read_bytes(path)

        # Portable even when the suite runs as root.
        monkeypatch.setattr(Path, "read_bytes", refuse_notes)
    assert main(["start", "claude", "--no-browser"]) == 2
    output = capsys.readouterr().err
    assert "Approval service:" not in output
    assert "notes.py" in output


@pytest.mark.parametrize("value", ["bad", "0", "-1", "nan", "inf"])
def test_invalid_proof_budget_is_reported_before_startup(
    monkeypatch: pytest.MonkeyPatch, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", value)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("invalid configuration started a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert main(["start", "claude", "--no-browser"]) == 2
    error = capsys.readouterr().err
    assert "CLAUZ3_PROOF_TIMEOUT_SECONDS must be a finite positive number" in error
    assert "Traceback" not in error


@pytest.mark.parametrize("empty", [False, True])
def test_ui_launches_workspace_and_cleans_up(
    empty: bool,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(
        tmp_path,
        monkeypatch,
        "import runpy, sys\n"
        "runpy.run_path("
        + repr(str(Path(__file__).parent / "fixtures/workspace_agent.py"))
        + ', run_name="__main__")\n',
        version="0.89.1",
    )
    if empty:
        shutil.rmtree(project / ".clauz3/cz3tools")
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    opened: list[str] = []

    def browser(url: str) -> bool:
        opened.append(url)
        from websockets.sync.client import connect
        from websockets.typing import Origin

        cookies = CookieJar()
        opener = build_opener(HTTPCookieProcessor(cookies))
        with opener.open(url, timeout=5) as response:
            page = response.read().decode()
        assert "Message agent" in page
        assert "workspace.js" in page
        assert "?key=" not in page
        origin = url.split("/ui/login")[0]
        with connect(
            origin.replace("http://", "ws://") + "/api/chat/acp",
            origin=Origin(origin),
            additional_headers={
                "Cookie": "; ".join(f"{c.name}={c.value}" for c in cookies)
            },
        ) as ws:
            for _ in range(30):
                message = json.loads(ws.recv(timeout=10))
                if (
                    message["method"] == "clauz3/state"
                    and message["params"]["sessionId"]
                ):
                    assert message["params"]["cwd"] == str(project.resolve())
                    assert message["params"]["libraries"] == (
                        [] if empty else ["email"]
                    )
                    break
            else:
                raise AssertionError(
                    "Launcher-created workspace did not start the fixture adapter"
                )
            ws.send(
                json.dumps({"method": "session/prompt", "params": {"prompt": "hello"}})
            )
            output = []
            for _ in range(30):
                message = json.loads(ws.recv(timeout=10))
                output.append(message)
                if message["method"] == "clauz3/turn_end":
                    break
            else:
                raise AssertionError("Launched conversation did not finish a turn")
            assert "Hello " in json.dumps(output)
        raise KeyboardInterrupt

    monkeypatch.setattr("clauz3.approvals.login_links.open_in_browser", browser)
    assert main(["ui", "claude"]) == 130
    assert len(opened) == 1
    with pytest.raises((URLError, OSError)):
        urlopen(opened[0].split("/ui/login")[0] + "/health", timeout=0.5)
    diagnostics = capsys.readouterr().err
    assert "Resume with:" not in diagnostics
    assert "/mcp" not in diagnostics
    assert "slash commands are disabled" in diagnostics


def test_ui_refuses_unreviewed_adapter(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_agent(
        tmp_path,
        monkeypatch,
        "raise AssertionError('must not launch')",
        version="9.9.9",
    )
    assert main(["ui", "--no-browser"]) == 2
    assert "UI requires claude-agent-acp 0.89.1" in capsys.readouterr().err


def test_ui_project_lease_conflict_is_actionable_and_does_not_create_history(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.libraries.discovery import global_library_root
    from clauz3.sessions.history import ConversationStore

    fake_agent(
        tmp_path,
        monkeypatch,
        "raise AssertionError('must not launch')",
        version="0.89.1",
    )
    store = ConversationStore(
        global_library_root() / "conversations.sqlite", str(project)
    )
    with store.lease():
        assert main(["ui", "--no-browser"]) == 2
    assert "This project already has a running workspace UI" in capsys.readouterr().err
    assert store.list() == []


@pytest.mark.parametrize(
    "bridges, foreground, inherits",
    [("terminal", True, True), ("terminal", False, False), ("", True, False)],
)
def test_ui_relays_the_terminal_to_the_service_only_for_the_terminal_bridge(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bridges: str,
    foreground: bool,
    inherits: bool,
) -> None:
    """Otherwise the service's stdin is /dev/null, so nothing typed reaches it.

    The service never gets the terminal itself: only the launcher reads it.
    """
    from clauz3.libraries.discovery import global_library_root
    from clauz3.sessions.history import ConversationStore

    fake_agent(
        tmp_path,
        monkeypatch,
        "raise AssertionError('must not launch')",
        version="0.89.1",
    )
    monkeypatch.setenv("CLAUZ3_BRIDGES", bridges)
    monkeypatch.setattr(launcher, "_foreground_terminal", lambda: foreground)
    monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/ttys-operator")
    monkeypatch.setattr(sys.stdin, "fileno", lambda: 0)
    services: list[dict[str, Any]] = []
    original = subprocess.Popen

    def record(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        if "clauz3.sessions.service" in args[0]:
            services.append(kwargs)
            kwargs = {**kwargs, "stdin": subprocess.DEVNULL}
        return original(*args, **kwargs)

    monkeypatch.setattr("clauz3.sessions.launcher.subprocess.Popen", record)
    store = ConversationStore(
        global_library_root() / "conversations.sqlite", str(project)
    )
    # The held lease makes the service exit as soon as it starts.
    with store.lease():
        assert main(["ui", "--no-browser"]) == 2
    (service,) = services
    terminal = service["env"].get("CLAUZ3_TERMINAL")
    attached = service["env"].get("CLAUZ3_TERMINAL_ATTACHED")
    if inherits:
        # A pipe the launcher writes, the terminal the bridge writes to, and
        # the descriptor it reports attaching on.
        assert isinstance(service["stdin"], int)
        assert terminal == "/dev/ttys-operator"
        assert attached is not None
        assert int(attached) in service["pass_fds"]
    else:
        assert service["stdin"] == subprocess.DEVNULL
        assert terminal is None
        assert attached is None
        assert len(service["pass_fds"]) == 1  # the listener alone
    declined = "The terminal bridge is off" in capsys.readouterr().err
    assert declined is (bridges == "terminal" and not foreground)


class _Relay:
    """A pseudo-terminal and the relay's pipes, as the launcher sets them up."""

    def __init__(self) -> None:
        self.keyboard, self.terminal = os.openpty()
        self.service, relay_end = os.pipe()
        attached, self.bridge = os.pipe()
        self.thread = threading.Thread(
            target=launcher._relay, args=(self.terminal, relay_end, attached)
        )

    def finish(self) -> None:
        self.thread.join(5)
        assert not self.thread.is_alive()

    def close(self) -> None:
        for fd in (self.keyboard, self.terminal, self.service, self.bridge):
            if fd != -1:
                os.close(fd)


@pytest.fixture
def relay() -> Iterator[_Relay]:
    pipes = _Relay()
    yield pipes
    pipes.thread.join(5)
    pipes.close()


def test_the_relay_copies_typing_only_once_the_bridge_listens(
    relay: _Relay,
) -> None:
    os.write(relay.keyboard, b"hello\n")
    relay.thread.start()
    # Nothing is read before the bridge says it listens.
    assert select.select([relay.service], [], [], 0.3)[0] == []
    os.write(relay.bridge, b"1")
    assert os.read(relay.service, 100) == b"hello\n"
    os.close(relay.keyboard)  # hang up
    relay.keyboard = -1
    relay.finish()
    assert os.read(relay.service, 100) == b""  # the service's input ended


def test_the_relay_stops_before_the_next_line_when_the_bridge_detaches(
    relay: _Relay,
) -> None:
    relay.thread.start()
    os.write(relay.bridge, b"1")
    os.close(relay.bridge)  # /quit
    relay.bridge = -1
    relay.finish()
    # A line typed afterwards stays with the terminal, not the service.
    os.write(relay.keyboard, b"ls\n")
    assert os.read(relay.terminal, 100) == b"ls\n"
    assert os.read(relay.service, 100) == b""


def test_a_bridge_that_never_attaches_is_reported_and_the_terminal_left_alone(
    relay: _Relay,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(launcher, "BRIDGE_ATTACH_TIMEOUT", 0.1)
    relay.thread.start()
    relay.finish()
    assert "The terminal bridge did not start" in capsys.readouterr().err
    os.write(relay.keyboard, b"ls\n")
    assert os.read(relay.terminal, 100) == b"ls\n"


class _Stdin:
    def __init__(self, tty: bool) -> None:
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty

    def fileno(self) -> int:
        return 0


@pytest.mark.parametrize(
    "tty, foreground, expected",
    [(True, "self", True), (True, "other", False), (True, "none", False)]
    + [(False, "self", False)],
)
def test_the_terminal_is_handed_over_only_from_the_foreground(
    monkeypatch: pytest.MonkeyPatch, tty: bool, foreground: str, expected: bool
) -> None:
    """A backgrounded ``clauz3 ui &`` must not let the service read the shell's
    input; nor may a terminal that is not the launcher's own."""

    def tcgetpgrp(fd: int) -> int:
        if foreground == "none":
            raise OSError(errno.ENOTTY, "not a controlling terminal")
        return os.getpgrp() + (0 if foreground == "self" else 1)

    monkeypatch.setattr(sys, "stdin", _Stdin(tty))
    monkeypatch.setattr(os, "tcgetpgrp", tcgetpgrp)
    assert launcher._foreground_terminal() is expected


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="needs pgrep")
def test_background_ui_stops_cleanly_on_sigterm(project: Path, tmp_path: Path) -> None:
    """``clauz3 ui &`` ignores SIGINT, so it says to use ``kill``, and SIGTERM
    stops the launcher, the service and the agent it started."""
    from websockets.sync.client import connect
    from websockets.typing import Origin

    agent_pid = tmp_path / "agent.pid"
    fixture = Path(__file__).parent / "fixtures/workspace_agent.py"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "claude-agent-acp"):
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\n"
            "import os, runpy, sys\n"
            "if sys.argv[1:] == ['--version']:\n"
            "    print('0.89.1')\n"
            "    raise SystemExit(0)\n"
            f"open({str(agent_pid)!r}, 'w').write(str(os.getpid()))\n"
            f"runpy.run_path({str(fixture)!r}, run_name='__main__')\n"
        )
        script.chmod(0o700)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    # As a non-interactive shell starts a background job: SIGINT ignored,
    # which survives exec. (preexec_fn is unsafe in a threaded process.)
    background = (
        "import os, signal, sys\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "os.execv(sys.executable, "
        "[sys.executable, '-m', 'clauz3', 'ui', '--no-browser'])\n"
    )
    ui = subprocess.Popen(
        [sys.executable, "-c", background],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    stderr = ui.stderr
    assert stderr is not None
    # A reader thread, so a stalled launcher fails the test instead of hanging.
    lines: queue.Queue[str] = queue.Queue()

    def read() -> None:
        for line in stderr:
            lines.put(line)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        output = ""
        deadline = time.monotonic() + 60
        while "workspace ready" not in output:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or ui.poll() is not None:
                pytest.fail(f"clauz3 ui did not become ready:\n{output}")
            with contextlib.suppress(queue.Empty):
                output += lines.get(timeout=min(remaining, 1))
        assert (
            f"It is running in the background; stop it with `kill {ui.pid}`." in output
        )
        assert "Ctrl-C" not in output
        # The link is never printed; it is saved for `clauz3 login-url`.
        from clauz3.approvals.login_links import login_url

        port = re.search(r"http://127\.0\.0\.1:(\d+)", output)
        assert port is not None, output
        login = login_url(int(port.group(1)))
        cookies = CookieJar()
        build_opener(HTTPCookieProcessor(cookies)).open(login, timeout=5).read()
        origin = login.split("/ui/login")[0]
        with connect(
            origin.replace("http://", "ws://") + "/api/chat/acp",
            origin=Origin(origin),
            additional_headers={
                "Cookie": "; ".join(f"{c.name}={c.value}" for c in cookies)
            },
        ) as ws:
            for _ in range(30):
                message = json.loads(ws.recv(timeout=10))
                if (
                    message["method"] == "clauz3/state"
                    and message["params"]["sessionId"]
                ):
                    break
            agent = int(agent_pid.read_text())
            (service,) = (
                int(pid)
                for pid in subprocess.run(
                    ["pgrep", "-P", str(ui.pid), "-f", "clauz3.sessions.service"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.split()
            )
            ui.send_signal(signal.SIGINT)
            with pytest.raises(subprocess.TimeoutExpired):
                ui.wait(timeout=0.5)
            # The browser is still connected while the workspace shuts down.
            ui.send_signal(signal.SIGTERM)
            assert ui.wait(timeout=15) == 143
        reader.join(timeout=5)
        assert "Approval service stopped." in "".join(lines.queue)
        deadline = time.monotonic() + 5
        while (_alive(service) or _alive(agent)) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(service)
        assert not _alive(agent)
    finally:
        if ui.poll() is None:
            ui.kill()
            ui.wait()


FOREGROUND_HINT = "Press Ctrl-C to stop (or run `kill {pid}` from another shell)."
BACKGROUND_HINT = "It is running in the background; stop it with `kill {pid}`."


@pytest.mark.parametrize(
    "ignored, stdin_tty, stderr_tty, foreground, hint",
    [
        (False, True, True, True, FOREGROUND_HINT),
        # A foreground `clauz3 ui < /dev/null`: stderr is still the terminal.
        (False, False, True, True, FOREGROUND_HINT),
        (True, True, True, True, BACKGROUND_HINT),
        (False, True, True, False, BACKGROUND_HINT),
        # No terminal at all, e.g. under a service manager.
        (False, False, False, True, BACKGROUND_HINT),
    ],
)
def test_stop_hint_says_how_this_process_can_be_stopped(
    monkeypatch: pytest.MonkeyPatch,
    ignored: bool,
    stdin_tty: bool,
    stderr_tty: bool,
    foreground: bool,
    hint: str,
) -> None:
    disposition = signal.SIG_IGN if ignored else signal.default_int_handler
    monkeypatch.setattr(signal, "getsignal", lambda signum: disposition)
    monkeypatch.setattr(sys, "stdin", _Stdin(stdin_tty))
    monkeypatch.setattr(sys, "stderr", _Stdin(stderr_tty))
    monkeypatch.setattr(launcher, "_foreground", lambda fd: foreground)
    assert launcher._stop_hint() == hint.format(pid=os.getpid())


def test_embedded_session_hands_the_host_its_bridge(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """An embedding host gets the key and the bridge, and runs Claude itself."""
    from clauz3.mcp import MCPClient

    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    # A host behind a proxy: the bridge must still reach the loopback service.
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    def forbidden(name: str) -> str:
        raise AssertionError(f"looked up {name}: embedded starts no agent")

    monkeypatch.setattr("clauz3.sessions.launcher.shutil.which", forbidden)
    key_read, key_write = os.pipe()
    stdin_read, stdin_write = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(stdin_read))
    argv = [
        "start",
        "claude",
        "--embedded",
        "--no-browser",
        "--approver-key-fd",
        str(key_write),
        "--policy",
        str(EMAIL / "approval-policy.json"),
    ]

    def host() -> dict[str, Any]:
        """The embedding host: read the session, drive the bridge, then hang up."""
        try:
            # A start that fails before the hand-off leaves the pipe open: time
            # out rather than hang the suite.
            if not select.select([key_read], [], [], 60)[0]:
                raise TimeoutError("no hand-off from clauz3")
            with os.fdopen(key_read) as stream:
                handed: dict[str, Any] = json.loads(stream.read())
            bridge = handed["mcp_server"]
            with MCPClient(
                command=bridge["command"],
                args=bridge["args"],
                env={**os.environ, **bridge["env"]},
            ) as client:
                handed["tool_names"] = {t["name"] for t in client.list_tools()}
                source = (EMAIL / "cases/only_bob_pass.py").read_text()
                handed["approved"] = client.call("run", source=source)
            return handed
        finally:
            os.close(stdin_write)

    # clauz3 installs signal handlers, so it runs on this thread; the host on another.
    with ThreadPoolExecutor(1) as pool:
        hosted = pool.submit(host)
        assert main(argv) == 0
        handed = hosted.result(timeout=30)
    assert handed["login_url"] == f"{handed['origin']}/ui/login?key={handed['key']}"
    assert set(handed) - {"tool_names", "approved"} == {
        "origin",
        "key",
        "login_url",
        "session_id",
        "mcp_server_name",
        "mcp_server",
        "allowed_tools",
        "tools",
        "setting_sources",
        "workspace_edit",
        "settings",
        "permission_mode",
        "cli_flags",
        "agent_env",
        "env_unset",
        "min_claude_version",
        "instructions",
    }
    # The same restriction set the terminal launch applies.
    assert handed["cli_flags"] == launcher.RESTRICTED_CLI_FLAGS
    assert handed["agent_env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert handed["env_unset"] == {
        "prefixes": launcher.SCRUBBED_ENV_PREFIXES,
        "names": launcher.SCRUBBED_ENV_NAMES,
    }
    assert "in their browser" not in handed["instructions"]
    assert handed["tools"] == [] and handed["setting_sources"] == []
    assert handed["permission_mode"] == "dontAsk"
    assert handed["settings"]["disableAllHooks"] is True
    assert handed["allowed_tools"] == launcher.SESSION_TOOLS
    assert "approvals panel" in handed["instructions"]
    bridge = handed["mcp_server"]
    # The bridge gets submission credentials only, and reaches the service
    # directly even behind a proxy (this test sets one).
    assert set(bridge["env"]) == {
        "CLAUZ3_APPROVAL_SERVICE",
        "CLAUZ3_APPROVAL_TOKEN",
        "CLAUZ3_APPROVAL_VERIFY_KEY",
        "CLAUZ3_PROOF_TIMEOUT_SECONDS",
        "no_proxy",
        "NO_PROXY",
    }
    assert bridge["env"]["no_proxy"].endswith(",127.0.0.1,localhost")
    assert handed["key"] not in json.dumps(bridge)
    assert handed["tool_names"] == {
        "run",
        "tools",
        "libraries",
        "status",
        "list_skills",
        "read_skill",
    }
    assert "approval: auto_approved receipt=clz2." in handed["approved"]
    with pytest.raises((URLError, OSError)):
        urlopen(handed["origin"] + "/health", timeout=0.5)
    captured = capfd.readouterr()
    assert handed["key"] not in captured.out + captured.err
    assert "(embedded)" in captured.err
    # The host owned the conversation: there is no record to resume.
    assert main(["resume", handed["session_id"], "--no-browser"]) == 2
    assert "error:" in capfd.readouterr().err


@pytest.mark.parametrize(
    "agent, flags, stdin, key, message",
    [
        ("claude", [], "pipe", False, "--embedded needs --approver-key-fd"),
        ("claude", ["--prompt", "hi"], "pipe", True, "--embedded starts no agent"),
        ("claude", ["--unrestricted"], "pipe", True, "always restricted"),
        ("claude", ["--model", "opus"], "pipe", True, "the host picks the model"),
        ("codex", [], "pipe", True, "supports claude only"),
        # /dev/null reads end-of-file at once: the session would stop as it starts.
        ("claude", [], "devnull", True, "pipe or socket the host keeps open"),
        ("claude", [], "closed", True, "pipe or socket the host keeps open"),
    ],
)
def test_embedded_refuses_what_the_host_could_not_restrict(
    agent: str,
    flags: list[str],
    stdin: str,
    key: bool,
    message: str,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("started a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    stdin_read, stdin_write = os.pipe()
    streams = {
        "pipe": os.fdopen(stdin_read),
        "devnull": open(os.devnull),  # noqa: SIM115
        "closed": None,
    }
    monkeypatch.setattr(sys, "stdin", streams[stdin])
    read, write = os.pipe()
    key_args = ["--approver-key-fd", str(write)] if key else []
    assert main(["start", agent, "--embedded", *key_args, *flags]) == 2
    assert message in capsys.readouterr().err
    for stream in streams.values():
        if stream is not None:
            stream.close()
    for fd in (stdin_write, read, write):
        os.close(fd)


def test_embedded_refuses_remote_control() -> None:
    """Only `clauz3 ui` has --remote; a library caller can still ask for both."""
    with pytest.raises(launcher.StartError, match="cannot be combined with --remote"):
        launcher.start_session(
            agent="claude", embedded=True, approver_key_fd=3, remote="lan"
        )


@pytest.mark.parametrize("module", [launcher, tools], ids=lambda m: m.__name__)
def test_launcher_doctests(module: Any) -> None:
    result = doctest.testmod(module, optionflags=doctest.ELLIPSIS)
    assert result.attempted > 0
    assert result.failed == 0
