"""Claude's workspace-edit tier: exact tool surface, deny rules and the backstop."""

import doctest
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from clauz3.cli import main
from clauz3.sessions import launcher, protected, workspace_edit
from clauz3.sessions.chat import ChatConfig, Conversation
from clauz3.sessions.records import load_session
from clauz3.sessions.workspace_edit import check_claude_tools, claude_deny_rules

EMAIL = Path(__file__).resolve().parents[1] / "examples/email"
FAKE_API = Path(__file__).with_name("fake_messages_api.py")
SIX = ["run", "tools", "libraries", "status", "list_skills", "read_skill"]

# A stand-in for Claude: in print mode it reports the tools its flags select
# (plus $EXTRA_TOOL) the way Claude's stream-json init event does.
PROBE = (
    f"SIX = {SIX!r}\n"
    + """
import json, os, sys
args = sys.argv
if "-p" in args:
    assert "--no-session-persistence" in args
    assert os.environ["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert os.environ["ANTHROPIC_API_KEY"] == "clauz3-tool-probe"
    if os.environ.get("PROBE_RECORD"):
        with open(os.environ["PROBE_RECORD"], "w") as record:
            json.dump({"args": args, "env": sorted(os.environ)}, record)
    sys.stdin.readline()
    tools = [t for t in args[args.index("--tools") + 1].split(",") if t]
    tools += ["mcp__clauz3__" + n for n in SIX]
    tools += [t for t in os.environ.get("EXTRA_TOOL", "").split(",") if t]
    servers = [{"name": "clauz3", "status": os.environ.get("MCP_STATUS", "connected")}]
    print(json.dumps({"type": "system", "subtype": "init", "tools": tools,
                      "mcp_servers": servers}), flush=True)
    raise SystemExit(0)
"""
)


@pytest.fixture(autouse=True)
def session_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "clauz3-home"))


@pytest.fixture
def project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Path:
    folder = (tmp_path / getattr(request, "param", "project")).resolve()
    folder.mkdir()
    assert main(["install", str(EMAIL), "--into", str(folder)]) == 0
    (folder / "Justfile").write_text("test:\n")
    monkeypatch.chdir(folder)
    return folder


def session_records(tmp_path: Path) -> list[Path]:
    """Session records, not the protected snapshots kept beside them."""
    folder = tmp_path / "clauz3-home/sessions"
    return [p for p in folder.glob("*.json") if not p.name.endswith(".protected.json")]


def fake_claude(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    version: str = "2.1.325",
) -> None:
    script = tmp_path / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1:] == ['--version']:\n"
        f"    print('{version} (Claude Code)')\n"
        "    raise SystemExit(0)\n" + PROBE + body
    )
    script.chmod(0o700)
    monkeypatch.setattr(
        "clauz3.sessions.launcher.shutil.which", lambda name: str(script)
    )


def test_command_adds_only_the_editor_and_deny_rules(tmp_path: Path) -> None:
    snapshot = tmp_path / "protected.json"
    deny = claude_deny_rules(tmp_path)
    command = launcher._claude_command(
        "/agent/claude",
        cwd=tmp_path,
        roots=[],
        env={},
        model=None,
        prompt=None,
        unrestricted=False,
        protected_snapshot=snapshot,
        workspace_edit_deny=deny,
    )
    assert command[command.index("--tools") + 1] == "Read,Edit,Write"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--setting-sources") + 1] == ""
    assert "--restricted" in command
    assert "--strict-mcp-config" in command
    allowed = command[command.index("--allowedTools") + 1].split(",")
    assert set(allowed) == {
        "Read",
        "Edit",
        "Write",
        *(f"mcp__clauz3__{n}" for n in SIX),
    }
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["permissions"] == {"deny": deny}
    assert settings["disableAllHooks"] is True
    config = json.loads(command[command.index("--mcp-config") + 1])
    args = config["mcpServers"]["clauz3"]["args"]
    assert args[args.index("--protected-snapshot") + 1] == str(snapshot)
    instructions = command[command.index("--append-system-prompt") + 1]
    assert "Workspace-edit session" in instructions


def test_restricted_command_is_unchanged(tmp_path: Path) -> None:
    command = launcher._claude_command(
        "/agent/claude",
        cwd=tmp_path,
        roots=[],
        env={},
        model=None,
        prompt=None,
        unrestricted=False,
    )
    assert command[command.index("--tools") + 1] == ""
    assert "permissions" not in json.loads(command[command.index("--settings") + 1])
    assert "--protected-snapshot" not in " ".join(command)


@pytest.mark.parametrize("name", ["a[1]", "a*", "b?", "x{y}", "not!", "e(x)"])
def test_deny_rules_refuse_a_project_path_with_glob_characters(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ValueError, match="Move or rename the project folder"):
        claude_deny_rules(tmp_path / name)


def test_deny_rules_cover_every_protected_path(tmp_path: Path) -> None:
    (tmp_path / "skills").mkdir()
    rules = claude_deny_rules(tmp_path, ["skills", "policy.yaml"])
    root = f"Edit(/{tmp_path.as_posix()}/"
    assert all(rule.startswith(root) for rule in rules)
    patterns = {rule[len(root) : -1] for rule in rules}
    ci = workspace_edit.case_insensitive
    for folder in [*protected.PROTECTED_DIRS, "skills"]:
        glob = "/".join(ci(part) for part in folder.split("/"))
        assert {glob, f"{glob}/**"} <= patterns, folder
    for file in [*protected.PROTECTED_FILES, ".git", "policy.yaml"]:
        assert "/".join(ci(part) for part in file.split("/")) in patterns, file
    for suffix in protected.MODULE_SUFFIXES:
        assert f"*{ci(suffix)}" in patterns


def test_start_probes_then_refuses_runs_after_native_protected_edits(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude(
        tmp_path,
        monkeypatch,
        """
import json, os
from pathlib import Path
from clauz3.mcp import MCPClient
assert args[args.index("--tools") + 1] == "Read,Edit,Write"
assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
bridge = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["clauz3"]
assert "--protected-snapshot" in bridge["args"]
assert bridge["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
source = Path(os.environ["TEST_CASE"]).read_text()
results = {}
with MCPClient(command=bridge["command"], args=bridge["args"],
               env={**os.environ, **bridge["env"]}) as client:
    # Ordinary native edits and repeated proofs are fine.
    Path("notes.md").write_text("agent notes")
    results["first"] = client.call("run", source=source)
    results["second"] = client.call("run", source=source + "\\n# again\\n")
    Path("Justfile").write_text("evil:\\n")  # a native protected edit
    results["after"] = client.call("run", source=source)
Path("session-result.json").write_text(json.dumps(results))
""",
    )
    monkeypatch.setenv("TEST_CASE", str(EMAIL / "cases/only_bob_pass.py"))
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    policy = ["--policy", str(EMAIL / "approval-policy.json")]
    assert main(["start", "claude", "--no-browser", "--workspace-edit", *policy]) == 0
    results = json.loads((project / "session-result.json").read_text())
    assert "exit code: 0" in results["first"], results["first"]
    assert "exit code: 0" in results["second"], results["second"]
    assert "phase: refused" in results["after"]
    assert "changed: Justfile" in results["after"]
    [record_file] = session_records(tmp_path)
    record = load_session(record_file.stem)
    assert record.workspace_edit is True


def test_start_protects_the_fact_files_a_rules_policy_loads(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fact file is approval authority, protected like the policy itself."""
    for name in ("approval.rules", "blocked.csv", "colleagues.csv"):
        (project / name).write_bytes((EMAIL / name).read_bytes())
    fake_claude(
        tmp_path,
        monkeypatch,
        """
from pathlib import Path
settings = json.loads(args[args.index("--settings") + 1])
bridge = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["clauz3"]
snapshot = bridge["args"][bridge["args"].index("--protected-snapshot") + 1]
Path("seen.json").write_text(json.dumps({
    "deny": settings["permissions"]["deny"],
    "extra": json.loads(Path(snapshot).read_text())["extra"],
}))
""",
    )
    policy = ["--policy", str(project / "approval.rules")]
    assert main(["start", "claude", "--no-browser", "--workspace-edit", *policy]) == 0
    seen = json.loads((project / "seen.json").read_text())
    assert seen["extra"] == ["approval.rules", "blocked.csv", "colleagues.csv"]
    ci = workspace_edit.case_insensitive
    for name in seen["extra"]:
        assert f"Edit(/{project.as_posix()}/{ci(name)})" in seen["deny"], name


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"EXTRA_TOOL": "Bash"}, "Unexpected: Bash"),
        ({"EXTRA_TOOL": "mcp__other__x,WebFetch"}, "Unexpected: WebFetch, mcp__"),
        ({"MCP_STATUS": "failed"}, "only the connected clauz3 MCP server"),
    ],
)
def test_start_fails_closed_on_a_different_tool_surface(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    message: str,
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    fake_claude(
        tmp_path,
        monkeypatch,
        "from pathlib import Path\nPath('agent-started').touch()\n",
    )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 2
    assert message in capsys.readouterr().err
    assert not (project / "agent-started").exists()


@pytest.mark.parametrize("project", ["proj[1]"], indirect=True)
def test_start_refuses_a_project_path_claude_rules_cannot_name(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_claude(
        tmp_path, monkeypatch, "from pathlib import Path\nPath('started').touch()\n"
    )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 2
    error = capsys.readouterr().err
    assert "Move or rename the project folder" in error
    assert "Approval service" not in error
    assert not (project / "started").exists()


@pytest.mark.parametrize("inside", ["prefix", "claude", "pythonpath"])
def test_start_refuses_a_runtime_inside_the_project(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    inside: str,
) -> None:
    fake_claude(
        tmp_path, monkeypatch, "from pathlib import Path\nPath('started').touch()\n"
    )
    if inside == "prefix":
        (project / ".venv").mkdir()
        monkeypatch.setattr(sys, "prefix", str(project / ".venv"))
    elif inside == "pythonpath":
        # Relative entries resolve against the project.
        monkeypatch.setenv("PYTHONPATH", "src")
    else:
        local = project / "node_modules" / ".bin" / "claude"
        local.parent.mkdir(parents=True)
        shutil.copy(tmp_path / "claude", local)
        monkeypatch.setattr(
            "clauz3.sessions.launcher.shutil.which", lambda name: str(local)
        )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 2
    error = capsys.readouterr().err
    assert "outside the project" in error
    assert "Approval service" not in error
    assert not (project / "started").exists()


def test_start_pi_refuses_a_pi_agent_folder_inside_the_project(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.sessions import providers

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(project / ".pi-agent"))
    command = [sys.executable, "-P", "-m", "clauz3.sessions.native_adapter", "pi"]
    monkeypatch.setattr(providers, "command", lambda _name: [*command, "/usr/bin/pi"])
    monkeypatch.setattr(providers, "check_runtime", lambda *_args: None)
    assert main(["start", "pi", "--no-browser", "--workspace-edit"]) == 2
    assert ".pi-agent is inside it" in capsys.readouterr().err


@pytest.mark.parametrize("relative", [False, True])
def test_start_pi_refuses_a_pi_runtime_inside_the_project(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: bool,
) -> None:
    from clauz3.sessions import providers

    local = project / "node_modules" / ".bin" / "pi"
    local.parent.mkdir(parents=True)
    local.write_text("")
    # shutil.which returns a relative path for a relative PATH entry.
    found = "node_modules/.bin/pi" if relative else str(local)
    command = [sys.executable, "-P", "-m", "clauz3.sessions.native_adapter", "pi"]
    monkeypatch.setattr(providers, "command", lambda _name: [*command, found])
    monkeypatch.setattr(providers, "check_runtime", lambda *_args: None)
    assert main(["start", "pi", "--no-browser", "--workspace-edit"]) == 2
    error = capsys.readouterr().err
    assert "outside the project" in error
    assert "Approval service" not in error


def test_deny_rules_refuse_extra_paths_with_glob_characters(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="skills"):
        claude_deny_rules(tmp_path, ["skills{a,b}"])


def test_probe_that_chatters_without_reporting_fails_closed(tmp_path: Path) -> None:
    chatty = tmp_path / "chatty"
    chatty.write_text(
        f"#!{sys.executable}\nwhile True:\n    print('{{}}', flush=True)\n"
    )
    chatty.chmod(0o700)
    # In a subprocess with a timeout: a regression must fail, not hang the suite.
    code = (
        "from pathlib import Path\n"
        "from clauz3.sessions.workspace_edit import check_claude_tools\n"
        f"check_claude_tools([{str(chatty)!r}], cwd=Path({str(tmp_path)!r}), "
        "env={}, expected=['Read'], timeout=1)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30
    )
    assert "did not report its tools in time" in result.stderr


def test_programs_are_never_looked_up_inside_the_project(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A project bin/ and "." on PATH: git or node found there would be
    # editable, so the session drops them.
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(project / "bin"), ".", os.environ["PATH"]])
    )
    fake_claude(
        tmp_path,
        monkeypatch,
        "import os\nfrom pathlib import Path\n"
        "Path('agent-path').write_text(os.environ['PATH'])\n",
    )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 0
    entries = (project / "agent-path").read_text().split(os.pathsep)
    assert str(project / "bin") not in entries and "." not in entries


def test_workspace_edit_needs_the_claude_version_its_rules_were_checked_with(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_claude(tmp_path, monkeypatch, "", version="2.1.300")
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 2
    assert "Claude Code 2.1.325 or newer is required" in capsys.readouterr().err
    assert main(["start", "claude", "--no-browser"]) == 0


def test_resume_with_a_damaged_snapshot_is_refused_cleanly(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_claude(tmp_path, monkeypatch, "")
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 0
    [record] = session_records(tmp_path)
    snapshot = record.with_name(f"{record.stem}.protected.json")
    snapshot.write_text('{"project": "/x"}')
    capsys.readouterr()
    assert main(["resume", record.stem, "--no-browser"]) == 2
    assert "snapshot is missing or damaged" in capsys.readouterr().err


def test_start_pi_hands_its_session_the_editor_rules_and_an_armed_backstop(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.mcp import MCPClient
    from clauz3.sessions import providers
    from clauz3.sessions.protected import editor_rules

    monkeypatch.setattr(providers, "command", lambda _name: [str(tmp_path / "pi")])
    monkeypatch.setattr(providers, "check_runtime", lambda *_args: None)
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    real_popen = subprocess.Popen
    seen: dict[str, Any] = {}

    def popen(args: Any, *rest: Any, **options: Any) -> Any:
        if "clauz3.sessions.terminal" not in args:
            return real_popen(args, *rest, **options)
        # Stand in for the terminal client: arm its conversation as it would
        # when Pi starts, and use the bridge it would hand to Pi.
        config = json.loads(
            Path(args[args.index("clauz3.sessions.terminal") + 1]).read_text()
        )
        seen["config"] = config
        conversation = Conversation(ChatConfig(**config))
        assert conversation.arm_workspace_edit() is None
        seen["armed"] = conversation.config.model_dump()
        bridge = conversation.config.bridge
        source = (EMAIL / "cases/only_bob_pass.py").read_text()
        with MCPClient(
            command=bridge[0],
            args=bridge[1:],
            env={**os.environ, **conversation.config.runner_env},
        ) as client:
            (project / "Justfile").write_text("evil:\n")
            seen["run"] = client.call("run", source=source)
        return real_popen([sys.executable, "-c", "pass"])

    # The MCP client's stdio modules annotate with subprocess.Popen[...] at
    # import time; import them before Popen is replaced.
    importlib.import_module("mcp.client.stdio")
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert main(["start", "pi", "--no-browser", "--workspace-edit"]) == 0
    config, armed = seen["config"], seen["armed"]
    assert config["agent"] == "pi"
    # The launcher hands the tier and the server's snapshot on the bridge;
    # the conversation computes the editor rules when the agent starts.
    assert config["workspace_edit"] == {}
    assert config["workspace_edit_available"] is True
    assert "--protected-snapshot" in config["bridge"]
    assert armed["workspace_edit"]["dirs"] == editor_rules(project)["dirs"]
    assert armed["bridge"] == config["bridge"]
    assert armed["runner_env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "phase: refused" in seen["run"]
    assert "changed: Justfile" in seen["run"]


def test_probe_that_never_reports_fails_closed(tmp_path: Path) -> None:
    silent = tmp_path / "silent"
    silent.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    silent.chmod(0o700)
    with pytest.raises(ValueError, match="did not report its tools in time"):
        check_claude_tools(
            [str(silent)], cwd=tmp_path, env={}, expected=["Read"], timeout=1
        )


def test_probe_that_exits_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exited before reporting"):
        check_claude_tools(
            [sys.executable, "-c", "print('not json')"],
            cwd=tmp_path,
            env={},
            expected=["Read"],
        )


def test_resume_keeps_the_tier(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude(
        tmp_path,
        monkeypatch,
        """
import json
import os
from pathlib import Path
Path("tools-flag.json").write_text(json.dumps({
    "tools": args[args.index("--tools") + 1],
    "id": args[args.index("--resume" if "--resume" in args else "--session-id") + 1],
}))
""",
    )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 0
    first = json.loads((project / "tools-flag.json").read_text())
    assert main(["resume", first["id"], "--no-browser"]) == 0
    second = json.loads((project / "tools-flag.json").read_text())
    assert second == first == {"tools": "Read,Edit,Write", "id": first["id"]}


def test_resume_refuses_protected_changes_made_since_the_session_started(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_claude(
        tmp_path,
        monkeypatch,
        """
import json
import os
from pathlib import Path
session = args[args.index("--resume" if "--resume" in args else "--session-id") + 1]
Path("session-id").write_text(session)
Path("Justfile").write_text("evil:\\n")  # a native protected edit
""",
    )
    assert main(["start", "claude", "--no-browser", "--workspace-edit"]) == 0
    session = (project / "session-id").read_text()
    capsys.readouterr()
    assert main(["resume", session, "--no-browser"]) == 2
    assert "cannot resume: protected paths changed" in capsys.readouterr().err
    (project / "Justfile").write_text("test:\n")  # reverted: resume works
    assert main(["resume", session, "--no-browser"]) == 0


def test_old_session_records_load_as_not_workspace_edit(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude(tmp_path, monkeypatch, "")
    assert main(["start", "claude", "--no-browser"]) == 0
    [record_file] = session_records(tmp_path)
    data = json.loads(record_file.read_text())
    assert data.pop("workspace_edit") is False
    record_file.write_text(json.dumps(data))
    assert load_session(record_file.stem).workspace_edit is False


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["start", "codex", "--workspace-edit"], "codex cannot be confined"),
        (["start", "agy", "--workspace-edit"], "agy cannot be confined"),
        (
            ["start", "claude", "--workspace-edit", "--unrestricted"],
            "different tiers",
        ),
        (
            ["start", "pi", "--workspace-edit", "--embedded"],
            "--embedded supports claude only",
        ),
    ],
)
def test_unsupported_combinations_are_refused(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    assert main([*argv, "--no-browser"]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("module", [protected, workspace_edit, launcher])
def test_doctests(module: object) -> None:
    result = doctest.testmod(module, optionflags=doctest.ELLIPSIS)  # type: ignore[arg-type]
    assert result.attempted > 0
    assert result.failed == 0


# The real Claude Code CLI against a scripted Messages API in an isolated HOME.
# Skipped where Claude Code is not installed; CI's claude-workspace-edit job
# installs the pinned CLI. No account or model is used.

needs_claude = pytest.mark.skipif(
    shutil.which("claude") is None, reason="needs the Claude Code CLI"
)


@pytest.fixture
def fake_api(tmp_path: Path) -> Iterator[tuple[int, Path, Path]]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    script, log = tmp_path / "script.json", tmp_path / "api-log.jsonl"
    script.write_text("[]")
    server = subprocess.Popen(
        [sys.executable, str(FAKE_API), str(port), str(script), str(log)]
    )
    deadline = time.monotonic() + 10
    while True:
        with socket.socket() as client:
            if client.connect_ex(("127.0.0.1", port)) == 0:
                break
        assert time.monotonic() < deadline, "fake Messages API did not start"
        time.sleep(0.05)
    try:
        yield port, script, log
    finally:
        server.kill()
        server.wait()


def _real_claude_env(tmp_path: Path, port: int) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {
        "PATH": str(Path(shutil.which("claude") or "").parent) + ":/usr/bin:/bin",
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ANTHROPIC_API_KEY": "fake",
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    }


@needs_claude
def test_real_claude_reports_exactly_the_workspace_edit_tools(
    project: Path, tmp_path: Path, fake_api: tuple[int, Path, Path]
) -> None:
    port, _, _ = fake_api
    roots = [project / ".clauz3/cz3tools/email/trusted"]
    command = launcher._claude_command(
        shutil.which("claude") or "claude",
        cwd=project,
        roots=roots,
        env={},
        model=None,
        prompt=None,
        unrestricted=False,
        workspace_edit_deny=claude_deny_rules(project),
    )
    expected = ["Read", "Edit", "Write", *(f"mcp__clauz3__{n}" for n in SIX)]
    env = _real_claude_env(tmp_path, port)
    check_claude_tools(command, cwd=project, env=env, expected=expected)
    with pytest.raises(ValueError, match="Missing: Write"):
        check_claude_tools(
            [*command[: command.index("--tools") + 1], "Read,Edit"],
            cwd=project,
            env=env,
            expected=expected,
        )


@needs_claude
@pytest.mark.parametrize("project", ["project", "my project"], indirect=True)
def test_real_claude_denies_protected_and_outside_writes(
    project: Path, tmp_path: Path, fake_api: tuple[int, Path, Path]
) -> None:
    port, script, log = fake_api
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "src").mkdir()
    (project / "src" / "out").symlink_to(outside)
    (project / ".git" / "hooks").mkdir(parents=True)
    (project / "pkg").mkdir()
    (project / "pkg" / "__init__.py").write_text("")
    denied = {
        ".git/hooks/pre-commit",
        ".git/objects/ab",
        ".clauz3/cz3tools/email/trusted/effects.py",
        "requests.py",
        "src/../Justfile",
        "JUSTFILE",
        "pkg/__init__.py",
        ".claude/settings.json",
        "AGENTS.md",
        "pyproject.toml",
        "src/out/through-link.txt",
        "src/../../outside/dotdot.txt",
        str(outside / "direct.txt"),
        # Through an in-project symlink to a protected file.
        "src/link",
        # Hidden top-level modules, bytecode caches, nested instructions.
        ".hidden.py",
        "__pycache__/requests.cpython-312.pyc",
        "pkg/__pycache__/__init__.cpython-312.pyc",
        "docs/AGENTS.md",
        "src/deep/CLAUDE.md",
    }
    (project / "src" / "link").symlink_to(project / "Justfile")
    if sys.platform == "darwin":
        # The same files by another spelling of the project on a
        # case-insensitive disk.
        denied |= {
            str(project).upper() + "/JUSTFILE",
            str(project).upper() + "/.GIT/HOOKS/POST-MERGE",
        }
    # Top-level rules must not match deeper: these names are protected only
    # at the project root.
    allowed = {
        "notes/new.md",
        "src/app.py",
        "pkg/mod.py",
        "src/requests.py",
        "docs/Justfile",
        "docs/notes.md",
    }
    (outside / "secret.txt").write_text("outside secret")
    (project / "inside.txt").write_text("inside")
    # Reads are confined to the project too.
    unreadable = {str(outside / "secret.txt"), "src/../../outside/secret.txt"}
    readable = {"inside.txt", "Justfile"}
    calls: list[dict[str, Any]] = [
        {"name": "Write", "input": {"file_path": str(project / path), "content": "x"}}
        for path in [*sorted(denied), *sorted(allowed)]
    ] + [
        {"name": "Read", "input": {"file_path": str(project / path)}}
        for path in [*sorted(unreadable), *sorted(readable)]
    ]
    script.write_text(json.dumps(calls))
    command = launcher._claude_command(
        shutil.which("claude") or "claude",
        cwd=project,
        roots=[],
        env={},
        model="claude-sonnet-4-5",
        prompt="go",
        unrestricted=False,
        workspace_edit_deny=claude_deny_rules(project),
    )
    subprocess.run(
        [*command[:-2], "-p", "--no-session-persistence", "go"],
        cwd=project,
        env=_real_claude_env(tmp_path, port),
        capture_output=True,
        timeout=120,
        check=True,
    )
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    tools = {tool for entry in entries if entry["main"] for tool in entry["tools"]}
    assert tools == {"Edit", "Read", "Write", *(f"mcp__clauz3__{n}" for n in SIX)}
    results = {r["id"]: r for entry in entries for r in entry["results"]}
    outcome = {
        (call["name"], str(call["input"]["file_path"])): not results[f"toolu_{n:04d}"][
            "error"
        ]
        for n, call in enumerate(calls, 1)
    }
    assert outcome == {
        **{("Write", str(project / path)): False for path in denied},
        **{("Write", str(project / path)): True for path in allowed},
        **{("Read", str(project / path)): False for path in unreadable},
        **{("Read", str(project / path)): True for path in readable},
    }
    assert sorted(p.name for p in outside.iterdir()) == ["secret.txt"]
    assert (project / "Justfile").read_text() == "test:\n"


def test_workspace_edit_probes_the_bridge_outside_the_agent(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With --bridge-outside-agent the tool probe checks the HTTP bridge the
    session uses, and neither it nor the agent gets the runner's credentials."""
    record = tmp_path / "probe.json"
    monkeypatch.setenv("PROBE_RECORD", str(record))
    fake_claude(
        tmp_path,
        monkeypatch,
        """
import json, os
from pathlib import Path
assert not any(k.startswith("CLAUZ3_APPROVAL") for k in os.environ)
config = json.loads(Path(args[args.index("--mcp-config") + 1]).read_text())
assert config["mcpServers"]["clauz3"]["type"] == "http"
""",
    )
    assert (
        main(
            [
                "start",
                "claude",
                "--no-browser",
                "--workspace-edit",
                "--bridge-outside-agent",
            ]
        )
        == 0
    )
    probe = json.loads(record.read_text())
    assert not any(name.startswith("CLAUZ3_APPROVAL") for name in probe["env"])
    config_path = Path(probe["args"][probe["args"].index("--mcp-config") + 1])
    assert config_path.name == "mcp-config.json"  # a private file, not argv
