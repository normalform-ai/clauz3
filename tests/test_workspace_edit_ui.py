"""Workspace edit in the browser workspace and for embedding hosts."""

import json
import os
import select
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clauz3.approvals.service import create_approval_app
from clauz3.cli import main
from clauz3.sessions import launcher, providers
from clauz3.sessions.chat import ChatConfig, Conversation, session_parameters
from clauz3.sessions.protected import editor_rules
from clauz3.sessions.workspace_edit import claude_deny_rules

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/workspace_agent.py"
EMAIL = ROOT / "examples/email"
SIX = ["run", "tools", "libraries", "status", "list_skills", "read_skill"]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = (tmp_path / "project").resolve()
    folder.mkdir()
    (folder / "Justfile").write_text("test:\n")
    return folder


def config(project: Path, agent: str = "pi", **update: Any) -> ChatConfig:
    fields: dict[str, Any] = {
        "agent": agent,
        "select_provider": True,
        "command": [sys.executable, str(FIXTURE), "--generic"],
        "cwd": str(project),
        "bridge": [sys.executable, "-m", "clauz3.sessions.tools", str(project)],
        "runner_env": {"CLAUZ3_APPROVAL_TOKEN": "submit"},
        "status_file": str(project.parent / "runs.json"),
    }
    return ChatConfig(**{**fields, **update})


def test_inventory_offers_workspace_edit_with_reasons() -> None:
    support: dict[Any, Any] = {
        p["id"]: p["workspaceEdit"] for p in providers.inventory(False)
    }
    assert support["claude"]["available"] and support["pi"]["available"]
    for agent in ("codex", "agy", "opencode"):
        assert not support[agent]["available"]
        assert support[agent]["reason"]
        assert support[agent]["docs"].endswith("/reference/cli/#workspace-edit")
    unrestricted: dict[Any, Any] = {
        p["id"]: p["workspaceEdit"] for p in providers.inventory(True)
    }
    assert not unrestricted["pi"]["available"]


def test_browser_claude_gets_the_cli_tier(project: Path) -> None:
    rules = editor_rules(project)
    options = session_parameters(config(project, "claude", workspace_edit=rules))[
        "_meta"
    ]["claudeCode"]["options"]
    cli = launcher._claude_command(
        "/claude",
        cwd=project,
        roots=[],
        env={},
        model=None,
        prompt=None,
        unrestricted=False,
        workspace_edit_deny=claude_deny_rules(project),
    )
    assert options["tools"] == cli[cli.index("--tools") + 1].split(",")
    assert sorted(options["allowedTools"]) == sorted(
        cli[cli.index("--allowedTools") + 1].split(",")
    )
    assert options["settings"] == json.loads(cli[cli.index("--settings") + 1])
    assert "restricted" in options["extraArgs"]
    assert options["settingSources"] == [] and options["strictMcpConfig"] is True
    assert "Workspace-edit session" in options["systemPrompt"]["append"]
    plain = session_parameters(config(project, "claude"))["_meta"]["claudeCode"]
    assert plain["options"]["tools"] == []
    assert "restricted" not in plain["options"]["extraArgs"]


# A stand-in for the adapter's Claude binary: in print mode it reports the
# tools its flags select (plus $EXTRA_TOOL), as Claude's init event does.
PROBE = f"""#!{sys.executable}
import json, os, sys
args = sys.argv
if args[1:] == ["--version"]:
    print(os.environ.get("FAKE_VERSION", "2.1.293") + " (Claude Code)")
    raise SystemExit(0)
assert "-p" in args and os.environ["ANTHROPIC_API_KEY"] == "clauz3-tool-probe"
sys.stdin.readline()
tools = [t for t in args[args.index("--tools") + 1].split(",") if t]
tools += ["mcp__clauz3__" + n for n in {SIX!r}]
tools += [t for t in os.environ.get("EXTRA_TOOL", "").split(",") if t]
print(json.dumps({{"type": "system", "subtype": "init", "tools": tools,
    "mcp_servers": [{{"name": "clauz3", "status": "connected"}}]}}), flush=True)
"""


@pytest.mark.parametrize("extra", ["", "Bash", "old"])
def test_browser_claude_runs_the_cli_probe_on_the_adapter_binary(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: str,
) -> None:
    binary = tmp_path / "claude"
    binary.write_text(PROBE)
    binary.chmod(0o700)
    # The adapter's binary, as claude-agent-acp would resolve it.
    monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", str(binary))
    if extra == "old":
        monkeypatch.setenv("FAKE_VERSION", "2.1.200")
    else:
        monkeypatch.setenv("EXTRA_TOOL", extra)
    conversation = Conversation(
        config(
            project,
            "claude",
            command=[str(tmp_path / "claude-agent-acp")],
            workspace_edit=editor_rules(project),
        )
    )
    directory = tmp_path / "private"
    directory.mkdir()
    if extra == "old":
        with pytest.raises(ValueError, match="2.1.293 or newer is required"):
            conversation.arm_workspace_edit(directory)
        return
    if extra:
        with pytest.raises(ValueError, match="Unexpected: Bash"):
            conversation.arm_workspace_edit(directory)
        return
    assert conversation.arm_workspace_edit(directory) == binary.resolve()
    bridge = conversation.config.bridge
    assert bridge[bridge.index("--protected-snapshot") + 1] == str(
        directory / "protected.json"
    )
    assert conversation.config.runner_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert conversation.protected_snapshot is not None


def test_runtime_inside_the_project_is_refused_in_the_browser(
    project: Path, tmp_path: Path
) -> None:
    inside = project / "node_modules" / ".bin" / "pi"
    conversation = Conversation(
        config(
            project,
            command=[sys.executable, "-m", "x", "pi", str(inside)],
            workspace_edit=editor_rules(project),
        )
    )
    with pytest.raises(ValueError, match="outside the project"):
        conversation.arm_workspace_edit(tmp_path)


def _client(app: Any) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345))


def _state(ws: Any, **wanted: Any) -> dict[str, Any]:
    for _ in range(120):
        message = ws.receive_json()
        if message["method"] == "clauz3/notice" and "notice" in wanted:
            return {"notice": message["params"]["text"]}
        params = message.get("params", {})
        if message["method"] == "clauz3/state" and all(
            params.get(key) == value for key, value in wanted.items()
        ):
            return dict(params)
    raise AssertionError(f"no state with {wanted}")


def test_ui_starts_resumes_and_guards_workspace_edit_conversations(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "session-params.json"
    monkeypatch.setenv("CLAUZ3_FIXTURE_SESSION_PARAMS", str(record))
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    cfg = config(project)
    monkeypatch.setattr(providers, "command", lambda _: cfg.command)
    monkeypatch.setattr(providers, "check_runtime", lambda *_: None)
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=cfg
    )
    with _client(app) as client:
        client.get("/ui/login?key=decide")
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ) as ws:
            first = _state(ws, workspaceEdit=False, sessionId="fixture")
            assert first["providers"]
            # An agent without the tier is refused, with its reason.
            ws.send_json(
                {
                    "method": "clauz3/new",
                    "params": {"agent": "codex", "workspaceEdit": True},
                }
            )
            assert (
                "Codex has no exact tool allowlist" in _state(ws, notice=True)["notice"]
            )
            ws.send_json(
                {
                    "method": "clauz3/new",
                    "params": {"agent": "pi", "workspaceEdit": True},
                }
            )
            edit = _state(ws, workspaceEdit=True, sessionId="fixture")
            for _ in range(100):
                if record.exists():
                    break
                ws.receive_json()
            params = json.loads(record.read_text())
            args = params["mcpServers"][0]["args"]
            assert "--protected-snapshot" in args
            assert params["_meta"]["clauz3"]["workspace_edit"] == editor_rules(project)
            env = {e["name"]: e["value"] for e in params["mcpServers"][0]["env"]}
            assert env["PYTHONDONTWRITEBYTECODE"] == "1"
            # Resume keeps the tier ...
            ws.send_json({"method": "clauz3/new", "params": {"agent": "pi"}})
            _state(ws, workspaceEdit=False, sessionId="fixture")
            ws.send_json(
                {"method": "clauz3/select", "params": {"id": edit["conversationId"]}}
            )
            resumed = _state(
                ws, conversationId=edit["conversationId"], sessionId="fixture"
            )
            assert resumed["workspaceEdit"] is True
            # ... and refuses protected changes made since it started.
            ws.send_json({"method": "clauz3/new", "params": {"agent": "pi"}})
            _state(ws, workspaceEdit=False, sessionId="fixture")
            (project / "Justfile").write_text("evil:\n")
            ws.send_json(
                {"method": "clauz3/select", "params": {"id": edit["conversationId"]}}
            )
            for _ in range(120):
                message = ws.receive_json()
                error = message.get("params", {}).get("error", "")
                if message["method"] == "clauz3/state" and error:
                    assert "Protected paths changed since this conversation" in error
                    assert "changed: Justfile" in error
                    break
            else:
                raise AssertionError("resume after a protected change was not refused")


def test_embedded_hands_the_host_the_workspace_edit_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.mcp import MCPClient

    project = (tmp_path / "project").resolve()
    project.mkdir()
    assert main(["install", str(EMAIL), "--into", str(project)]) == 0
    (project / "Justfile").write_text("test:\n")
    monkeypatch.chdir(project)
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUZ3_PROOF_TIMEOUT_SECONDS", "20")
    key_read, key_write = os.pipe()
    stdin_read, stdin_write = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(stdin_read))

    def host() -> dict[str, Any]:
        try:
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
                (project / "Justfile").write_text("evil:\n")
                source = (EMAIL / "cases/only_bob_pass.py").read_text()
                handed["run"] = client.call("run", source=source)
            return handed
        finally:
            os.close(stdin_write)

    argv = [
        "start",
        "claude",
        "--embedded",
        "--workspace-edit",
        "--no-browser",
        "--approver-key-fd",
        str(key_write),
    ]
    with ThreadPoolExecutor(1) as pool:
        hosted = pool.submit(host)
        assert main(argv) == 0
        handed = hosted.result(timeout=60)
    assert handed["workspace_edit"] is True
    assert handed["tools"] == ["Read", "Edit", "Write"]
    assert set(handed["allowed_tools"]) == {
        "Read",
        "Edit",
        "Write",
        *(f"mcp__clauz3__{n}" for n in SIX),
    }
    assert handed["settings"]["permissions"]["deny"] == claude_deny_rules(project)
    assert handed["verify"]["tools"] == [
        "Read",
        "Edit",
        "Write",
        *(f"mcp__clauz3__{n}" for n in SIX),
    ]
    assert "--restricted" in handed["cli_flags"]
    assert "--protected-snapshot" in handed["mcp_server"]["args"]
    assert "phase: refused" in handed["run"]
    assert "changed: Justfile" in handed["run"]


@pytest.mark.parametrize("layout", ["nested", "hoisted"])
def test_adapter_binary_is_found_where_npm_puts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    import platform

    from clauz3.sessions.workspace_edit import adapter_claude_binary

    monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
    modules = tmp_path / "lib" / "node_modules"
    adapter = modules / "@agentclientprotocol" / "claude-agent-acp"
    (adapter / "dist").mkdir(parents=True)
    (adapter / "dist" / "index.js").write_text("")
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(machine, machine)
    base = adapter / "node_modules" if layout == "nested" else modules
    binary = (
        base / "@anthropic-ai" / f"claude-agent-sdk-{sys.platform}-{arch}" / "claude"
    )
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    assert adapter_claude_binary(str(adapter / "dist" / "index.js")) == binary
    binary.unlink()
    with pytest.raises(ValueError, match="could not find the Claude Code binary"):
        adapter_claude_binary(str(adapter / "dist" / "index.js"))


def test_an_unlisted_provider_never_gets_the_tier() -> None:
    assert not providers.workspace_edit_support("future-agent", False)["available"]
    with pytest.raises(ValueError, match="not implemented"):
        providers.check_workspace_edit("future-agent", False)


def test_arming_twice_or_without_readable_git_is_refused(
    project: Path, tmp_path: Path
) -> None:
    armed = Conversation(
        config(
            project, bridge=["python", "--protected-snapshot", "x"], workspace_edit={}
        )
    )
    with pytest.raises(ValueError, match="already armed"):
        armed.arm_workspace_edit(tmp_path)
    (project / ".git").write_text("gitdir: /nonexistent/clauz3-gitdir\n")
    broken = Conversation(config(project, workspace_edit={}))
    with pytest.raises(ValueError, match="cannot read the project's git configuration"):
        broken.arm_workspace_edit(tmp_path)


def test_embedded_workspace_edit_instructions_have_one_file_access_rule() -> None:
    spec = launcher.embedded_session(
        session_id="s",
        bridge=["py"],
        runner_env={},
        no_proxy="lo",
        workspace_edit_deny=["Edit(//p/x)"],
    )
    instructions = str(spec["instructions"])
    assert "Workspace-edit session" in instructions
    assert "All file access and effects must go through" not in instructions
    assert spec["min_claude_version"] == "2.1.325"
    plain = launcher.embedded_session(
        session_id="s", bridge=["py"], runner_env={}, no_proxy="lo"
    )
    assert "All file access and effects must go through" in str(plain["instructions"])
