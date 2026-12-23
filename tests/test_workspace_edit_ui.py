"""Workspace edit in the browser workspace and for embedding hosts."""

import json
import os
import select
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clauz3.approvals.service import create_approval_app
from clauz3.cli import main
from clauz3.sessions import launcher, providers
from clauz3.sessions.chat import ChatConfig, Conversation, session_parameters
from clauz3.sessions.protected import editor_rules, take_snapshot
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


def config(
    project: Path, agent: str = "pi", *, server: bool = False, **update: Any
) -> ChatConfig:
    """A chat config; ``server`` makes it a workspace-edit server's, whose
    bridges carry the project's protected-path snapshot (as the launcher
    hands them)."""
    fields: dict[str, Any] = {
        "agent": agent,
        "select_provider": True,
        "command": [sys.executable, str(FIXTURE), "--generic"],
        "cwd": str(project),
        "bridge": [sys.executable, "-m", "clauz3.sessions.tools", str(project)],
        "runner_env": {"CLAUZ3_APPROVAL_TOKEN": "submit"},
        "status_file": str(project.parent / "runs.json"),
    }
    if server:
        snapshot = project.parent / f"server-snapshot-{project.name}.json"
        snapshot.write_text(take_snapshot(project).to_json())
        fields["bridge"] = [*fields["bridge"], "--protected-snapshot", str(snapshot)]
        fields["workspace_edit_available"] = True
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
    rules = {**editor_rules(project), "claudeDeny": claude_deny_rules(project)}
    options = session_parameters(
        config(project, "claude", server=True, workspace_edit=rules)
    )["_meta"]["claudeCode"]["options"]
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
    prompt = options["systemPrompt"]["append"]
    # One file-access rule: the tier's, not the restricted sentence too.
    assert "Workspace-edit session" in prompt
    assert "All effects go through clauz3 run." not in prompt
    plain = session_parameters(config(project, "claude"))["_meta"]["claudeCode"]
    assert plain["options"]["tools"] == []
    assert plain["options"]["systemPrompt"]["append"].endswith(
        "All effects go through clauz3 run."
    )
    assert "restricted" not in plain["options"]["extraArgs"]


# A stand-in for the adapter's Claude binary: in print mode it reports the
# tools its flags select (plus $EXTRA_TOOL), as Claude's init event does.
PROBE = f"""#!{sys.executable}
import json, os, sys
args = sys.argv
if "CLAUZ3_APPROVAL_SIGNING_KEY" in os.environ or (
    "CLAUZ3_APPROVAL_DECISION_TOKEN" in os.environ
):
    raise SystemExit("the service's credentials reached the Claude binary")
if args[1:] == ["--version"]:
    print(os.environ.get("FAKE_VERSION", "2.1.325") + " (Claude Code)")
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
    # The approval service holds these; neither the version check nor the
    # probe may pass them on.
    monkeypatch.setenv("CLAUZ3_APPROVAL_SIGNING_KEY", "secret-signing-key")
    monkeypatch.setenv("CLAUZ3_APPROVAL_DECISION_TOKEN", "secret-decision")
    if extra == "old":
        monkeypatch.setenv("FAKE_VERSION", "2.1.200")
    else:
        monkeypatch.setenv("EXTRA_TOOL", extra)
    conversation = Conversation(
        config(
            project,
            "claude",
            server=True,
            command=[str(tmp_path / "claude-agent-acp")],
            workspace_edit={},
        )
    )
    if extra == "old":
        # An operator's own binary needs the CLI's floor.
        with pytest.raises(ValueError, match="2.1.325 or newer is required"):
            conversation.arm_workspace_edit()
        return
    if extra:
        with pytest.raises(ValueError, match="Unexpected: Bash"):
            conversation.arm_workspace_edit()
        return
    assert conversation.arm_workspace_edit() == binary.resolve()
    assert "--protected-snapshot" in conversation.config.bridge
    assert conversation.config.runner_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert conversation.protected_snapshot is not None


def test_runtime_inside_the_project_is_refused_in_the_browser(
    project: Path, tmp_path: Path
) -> None:
    inside = project / "node_modules" / ".bin" / "pi"
    conversation = Conversation(
        config(
            project,
            server=True,
            command=[sys.executable, "-m", "x", "pi", str(inside)],
            workspace_edit={},
        )
    )
    with pytest.raises(ValueError, match="outside the project"):
        conversation.arm_workspace_edit()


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
    cfg = config(project, server=True)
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
            # On a workspace-edit server a restricted conversation's runs are
            # checked against the protected paths too.
            restricted = json.loads(record.read_text())
            assert "--protected-snapshot" in restricted["mcpServers"][0]["args"]
            assert "workspace_edit" not in restricted["_meta"]["clauz3"]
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


def test_arming_needs_the_server_snapshot_and_readable_git(
    project: Path, tmp_path: Path
) -> None:
    # Only a workspace-edit server's bridges carry the snapshot.
    unarmed = Conversation(config(project, workspace_edit={}))
    with pytest.raises(ValueError, match="started with --workspace-edit"):
        unarmed.arm_workspace_edit()
    broken = Conversation(config(project, server=True, workspace_edit={}))
    (project / ".git").write_text("gitdir: /nonexistent/clauz3-gitdir\n")
    with pytest.raises(ValueError, match="cannot read the project's git configuration"):
        broken.arm_workspace_edit()


def test_an_unarmed_tier_is_never_handed_to_an_agent(project: Path) -> None:
    with pytest.raises(ValueError, match="not armed"):
        session_parameters(config(project, "claude", workspace_edit={}))
    with pytest.raises(ValueError, match="not armed"):
        session_parameters(config(project, "pi", workspace_edit=editor_rules(project)))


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


def test_the_bundled_adapter_binary_has_its_own_checked_floor(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.sessions import workspace_edit

    binary = tmp_path / "claude"
    binary.write_text(PROBE)
    binary.chmod(0o700)
    monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
    monkeypatch.setattr(workspace_edit, "adapter_claude_binary", lambda _a: binary)
    monkeypatch.setenv("FAKE_VERSION", "2.1.293")
    conversation = Conversation(
        config(
            project,
            "claude",
            server=True,
            command=[str(tmp_path / "claude-agent-acp")],
            workspace_edit={},
        )
    )
    assert conversation.arm_workspace_edit() == binary


RECORDER = f"""#!{sys.executable}
import json, os, sys, time
with open(os.environ["RECORD"], "a") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["--version"]:
    print("2.1.325 (Claude Code)")
    raise SystemExit(0)
time.sleep(3)
"""


@pytest.mark.skipif(
    shutil.which("claude-agent-acp") is None, reason="needs claude-agent-acp"
)
def test_real_adapter_forwards_the_workspace_edit_flags(
    project: Path, tmp_path: Path
) -> None:
    """The browser tier relies on the pinned adapter turning the session's
    options into the CLI flags the probe checks; pin that with the real
    adapter and a binary that records how it is started."""
    recorder = tmp_path / "recorder"
    recorder.write_text(RECORDER)
    recorder.chmod(0o700)
    record = tmp_path / "record.jsonl"
    bridge = [sys.executable, "-m", "clauz3.sessions.tools", str(project)]
    bridge += ["--protected-snapshot", str(tmp_path / "protected.json")]
    parameters = session_parameters(
        config(
            project,
            "claude",
            bridge=bridge,
            workspace_edit={
                **editor_rules(project),
                "claudeDeny": claude_deny_rules(project),
            },
        )
    )
    home = tmp_path / "home"
    home.mkdir()
    adapter = subprocess.Popen(
        [shutil.which("claude-agent-acp") or "claude-agent-acp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=project,
        text=True,
        env={
            **os.environ,
            "HOME": str(home),
            "CLAUDE_CODE_EXECUTABLE": str(recorder),
            "RECORD": str(record),
        },
    )
    assert adapter.stdin is not None and adapter.stdout is not None

    def send(message: dict[str, Any]) -> dict[str, Any]:
        """Send a request and wait, with a deadline, for its own reply."""
        assert adapter.stdin is not None and adapter.stdout is not None
        adapter.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        adapter.stdin.flush()
        seen: list[str] = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready, _, _ = select.select([adapter.stdout], [], [], 1)
            if not ready:
                continue
            line = adapter.stdout.readline()
            if not line:
                break
            seen.append(line)
            reply: dict[str, Any] = json.loads(line)
            if reply.get("id") == message["id"]:
                return reply
        raise AssertionError(f"no reply to {message['method']}: {seen}")

    try:
        send({"id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        send({"id": 2, "method": "session/new", "params": parameters})
    finally:
        adapter.kill()
        adapter.wait()
    runs = [json.loads(line) for line in record.read_text().splitlines()]
    [argv] = [args for args in runs if "--tools" in args]
    assert "--restricted" in argv
    assert argv[argv.index("--tools") + 1] == "Read,Edit,Write"
    assert set(argv[argv.index("--allowedTools") + 1].split(",")) == {
        "Read",
        "Edit",
        "Write",
        *(f"mcp__clauz3__{n}" for n in SIX),
    }
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["permissions"]["deny"] == claude_deny_rules(project)
    assert settings["disableAllHooks"] is True
    mcp = json.loads(argv[argv.index("--mcp-config") + 1])
    assert set(mcp["mcpServers"]) == {"clauz3"}
    assert "--protected-snapshot" in mcp["mcpServers"]["clauz3"]["args"]
    assert "--strict-mcp-config" in argv


def test_operator_library_changes_rebaseline_the_workspace(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    sessions = SessionManager(FastAPI(), config(project, server=True))
    before = sessions.protected_flag()
    assert before[0] == "--protected-snapshot"
    # A library change (under .clauz3/) is adopted ...
    (project / ".clauz3" / "cz3tools").mkdir(parents=True, exist_ok=True)
    (project / ".clauz3" / "cz3tools" / "new.py").write_text("")
    sessions.rebaseline()
    after = sessions.protected_flag()
    assert after != before
    from clauz3.sessions.protected import Snapshot, changes

    assert changes(Snapshot.from_json(Path(after[1]).read_text())) == []
    # Bridges handed to other sessions follow the new baseline.
    sessions.shared = {"bridge": ["python", *before]}
    sessions.rebaseline()
    assert sessions.session_config("bridge").bridge[-1] == sessions.protected_flag()[1]
    # A server started without --workspace-edit arms nothing and offers nothing.
    plain = SessionManager(FastAPI(), config(project))
    assert plain.protected_flag() == [] and not plain.edit_available()


def test_ui_without_the_server_flag_greys_out_workspace_edit(project: Path) -> None:
    inventory = Conversation(config(project)).provider_inventory
    support: Any = next(p for p in inventory if p["id"] == "claude")["workspaceEdit"]
    assert support["available"] is False
    assert "--workspace-edit" in support["reason"]
    served = Conversation(config(project, server=True)).provider_inventory
    support = next(p for p in served if p["id"] == "claude")["workspaceEdit"]
    assert support["available"] is True


def test_ui_starts_a_claude_workspace_edit_conversation_end_to_end(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "session-params.json"
    binary = tmp_path / "claude"
    binary.write_text(PROBE)
    binary.chmod(0o700)
    monkeypatch.setenv("CLAUZ3_FIXTURE_SESSION_PARAMS", str(record))
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", str(binary))
    monkeypatch.setenv("PATH", os.pathsep.join([".", os.environ["PATH"]]))
    cfg = config(project, "claude", server=True, command=[sys.executable, str(FIXTURE)])
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=cfg
    )
    with _client(app) as client:
        client.get("/ui/login?key=decide")
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ) as ws:
            _state(ws, workspaceEdit=False, sessionId="fixture")
            ws.send_json(
                {
                    "method": "clauz3/new",
                    "params": {"agent": "claude", "workspaceEdit": "yes"},
                }
            )
            assert "true or false" in _state(ws, notice=True)["notice"]
            ws.send_json(
                {
                    "method": "clauz3/new",
                    "params": {"agent": "claude", "workspaceEdit": True},
                }
            )
            _state(ws, workspaceEdit=True, sessionId="fixture")
            for _ in range(100):
                if record.exists() and "Read" in record.read_text():
                    break
                ws.receive_json()
    params = json.loads(record.read_text())
    options = params["_meta"]["claudeCode"]["options"]
    assert options["tools"] == ["Read", "Edit", "Write"]
    assert "restricted" in options["extraArgs"]
    assert options["settings"]["permissions"]["deny"] == claude_deny_rules(project)
    assert "--protected-snapshot" in params["mcpServers"][0]["args"]
    # The adapter runs the binary the probe checked, on a PATH without the
    # project.
    assert params["_env"]["CLAUDE_CODE_EXECUTABLE"] == str(binary)
    assert "." not in params["_env"]["PATH"].split(os.pathsep)


def test_a_saved_workspace_edit_conversation_cannot_start_unrestricted(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    sessions = SessionManager(FastAPI(), config(project, "pi", unrestricted=True))
    saved = {"id": "x", "state": {"agent": "pi", "workspaceEdit": True}, "history": []}
    selected = sessions.selected_config(saved)
    assert "--unrestricted" in selected.startup_error


def test_ui_refuses_workspace_edit_with_unrestricted(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    assert main(["ui", "--workspace-edit", "--unrestricted", "--no-browser"]) == 2
    assert "different tiers" in capsys.readouterr().err


def test_the_server_default_tier_stays_in_the_launch_project(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    sessions = SessionManager(
        FastAPI(), config(project, "pi", server=True, workspace_edit={})
    )
    assert sessions.selected_config(None).workspace_edit == {}
    assert sessions.session_config("bridge").workspace_edit == {}
    # Elsewhere (a workspace switched to), the default tier does not apply.
    other = tmp_path / "other"
    other.mkdir()
    sessions.config = sessions.config.model_copy(update={"cwd": str(other)})
    assert sessions.selected_config(None).workspace_edit is None
    assert sessions.session_config("bridge").workspace_edit is None
    with pytest.raises(ValueError, match="not started with workspace edit"):
        sessions.selected_config(None, workspace_edit=True)


def test_library_changes_never_rebaseline_over_unexplained_changes(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    sessions = SessionManager(FastAPI(), config(project, server=True))
    before = sessions.protected_flag()
    sessions.check_baseline()
    (project / "Justfile").write_text("native change\n")
    with pytest.raises(ValueError, match="changed: Justfile"):
        sessions.check_baseline()
    assert sessions.protected_flag() == before


def test_the_tutorial_is_refused_with_workspace_edit(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    assert main(["ui", "--tutorial", "--workspace-edit", "--no-browser"]) == 2
    assert "restricted browser UI session" in capsys.readouterr().err


def test_a_rebaseline_never_adopts_changes_outside_the_libraries(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    sessions = SessionManager(FastAPI(), config(project, server=True))
    before = sessions.protected_flag()
    (project / "Justfile").write_text("changed during the library change\n")
    with pytest.raises(ValueError, match="changed: Justfile"):
        sessions.rebaseline()
    assert sessions.protected_flag() == before


def test_a_legacy_tools_library_change_is_adopted(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from clauz3.sessions.chat import SessionManager

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    (project / "tools" / "acme").mkdir(parents=True)
    sessions = SessionManager(FastAPI(), config(project, server=True))
    before = sessions.protected_flag()
    (project / "tools" / "acme" / "effects.py").write_text("")
    sessions.rebaseline()
    assert sessions.protected_flag() != before
