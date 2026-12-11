"""Fail-closed runtime selection and the actual Pi SDK's tool execution boundary."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from clauz3.sessions import providers
from clauz3.sessions.native_adapter import NativeAdapter, restricted_pi_environment


def test_restricted_pi_runtime_is_optional_and_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("clauz3.sessions.providers.shutil.which", lambda _: "/node")
    entry = tmp_path / "dist/cli.js"
    entry.parent.mkdir()
    entry.touch()
    (entry.parent / "index.js").touch()
    package = tmp_path / "package.json"
    for name, version, valid in [
        ("@earendil-works/pi-coding-agent", providers.PI_VERSION, True),
        ("@earendil-works/pi-coding-agent", "999.0.0", False),
        ("@mariozechner/pi-coding-agent", providers.PI_VERSION, False),
    ]:
        package.write_text(json.dumps({"name": name, "version": version}))
        if valid:
            providers.check_runtime("pi", [str(entry)], False)
        else:
            with pytest.raises(ValueError, match="Restricted Pi requires"):
                providers.check_runtime("pi", [str(entry)], False)
        providers.check_runtime("pi", [str(entry)], True)
    providers.check_mode("pi", False)


def test_restricted_pi_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "NODE_OPTIONS",
        "NODE_PATH",
        "PI_CODING_AGENT_DIR",
        "OPENAI_BASE_URL",
        "CLAUZ3_APPROVAL_SIGNING_KEY",
        "CLAUZ3_APPROVAL_DECISION_TOKEN",
    ):
        monkeypatch.setenv(name, "must-not-inherit")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "literal-test-key")
    environment = restricted_pi_environment()
    assert "must-not-inherit" not in environment.values()
    assert environment["ANTHROPIC_API_KEY"] == "literal-test-key"
    assert environment["PI_OFFLINE"] == "1"


@pytest.mark.parametrize("variable", ["CLAUZ3_HOME", "XDG_DATA_HOME"])
def test_restricted_pi_bridge_sees_the_same_library_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """The bridge under Pi inherits this environment; its libraries tool must
    resolve the same global root as under the other providers."""
    from clauz3.libraries.discovery import global_library_root

    monkeypatch.delenv("CLAUZ3_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv(variable, str(tmp_path))
    expected = global_library_root()
    assert expected.is_relative_to(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from clauz3.libraries.discovery import global_library_root; "
            "print(global_library_root())",
        ],
        env=restricted_pi_environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(result.stdout.strip()) == expected


def test_pi_rejects_credential_commands_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr("clauz3.sessions.native_adapter.pi_sdk", lambda _: tmp_path)
    (tmp_path / "auth.json").write_text(
        json.dumps(
            {
                "test": {"type": "api_key", "key": "!touch escaped"},
            }
        )
    )

    async def check() -> None:
        adapter = NativeAdapter("pi", "unused")
        try:
            with pytest.raises(ValueError, match="credential commands are disabled"):
                await adapter.start(
                    {
                        "cwd": str(tmp_path),
                        "mcpServers": [
                            {
                                "name": "clauz3",
                                "command": "unused",
                                "args": [],
                                "env": [],
                            }
                        ],
                    },
                    resume=False,
                )
            assert adapter.process is None
        finally:
            await adapter.close()

    asyncio.run(check())


def test_pi_resume_cannot_change_confinement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.sessions.native_adapter import session_path

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path))
    identifier = "11111111-1111-4111-8111-111111111111"
    session_path(identifier).write_text(
        json.dumps(
            {
                "agent": "pi",
                "cwd": str(tmp_path),
                "restricted": False,
                "native_id": "old",
            }
        )
    )

    async def check() -> None:
        adapter = NativeAdapter("pi", "unused")
        try:
            params: dict[str, Any] = {"sessionId": identifier, "cwd": str(tmp_path)}
            with pytest.raises(ValueError, match="change Pi confinement mode"):
                await adapter.start(params, resume=True)
            assert adapter.process is None
        finally:
            await adapter.close()

    asyncio.run(check())


def test_installed_pi_sdk_confinement(tmp_path: Path) -> None:
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("Optional pinned Pi runtime is not installed")
    try:
        sdk = providers.pi_sdk(executable)
    except ValueError:
        pytest.skip("Optional pinned Pi runtime is not installed")
    fixture = Path(__file__).with_name("fixtures") / "pi_confinement.mjs"
    result = subprocess.run(
        ["node", str(fixture), str(sdk), str(tmp_path)],
        env=restricted_pi_environment(),
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "confinement and resume verified" in result.stdout


def test_pi_reports_safe_model_error_through_native_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("Optional pinned Pi runtime is not installed")
    try:
        providers.pi_sdk(executable)
    except ValueError:
        pytest.skip("Optional pinned Pi runtime is not installed")
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))

    async def check() -> None:
        assert executable is not None
        adapter = NativeAdapter("pi", executable)
        try:
            with pytest.raises(
                ValueError, match="^Choose an exact Pi --model provider/model$"
            ):
                await adapter.start(
                    {
                        "cwd": str(tmp_path),
                        "_meta": {"clauz3": {"model": "missing/provider-model"}},
                        "mcpServers": [
                            {
                                "name": "clauz3",
                                "command": sys.executable,
                                "args": [
                                    "-P",
                                    "-m",
                                    "clauz3.sessions.tools",
                                    str(tmp_path),
                                ],
                                "env": [],
                            }
                        ],
                    },
                    resume=False,
                )
            assert not list((tmp_path / "home/native-sessions").glob("*.json"))
        finally:
            await adapter.close()

    asyncio.run(check())


def _editor_rules(tmp_path: Path) -> Path:
    from clauz3.sessions.protected import editor_rules

    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(editor_rules(tmp_path / "project", ["policy.yaml"])))
    return rules


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_workspace_editor_confines_paths(tmp_path: Path) -> None:
    fixture = Path(__file__).with_name("fixtures") / "workspace_editor_check.mjs"
    result = subprocess.run(
        ["node", str(fixture), str(_editor_rules(tmp_path)), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "workspace editor checks passed" in result.stdout


def test_installed_pi_sdk_workspace_edit(tmp_path: Path) -> None:
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("Optional pinned Pi runtime is not installed")
    try:
        sdk = providers.pi_sdk(executable)
    except ValueError:
        pytest.skip("Optional pinned Pi runtime is not installed")
    fixture = Path(__file__).with_name("fixtures") / "pi_workspace_edit.mjs"
    result = subprocess.run(
        ["node", str(fixture), str(sdk), str(_editor_rules(tmp_path)), str(tmp_path)],
        env=restricted_pi_environment(),
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "workspace-edit verified" in result.stdout


@pytest.mark.parametrize(
    ("saved", "requested"),
    [(False, {"workspace_edit": {"dirs": [], "files": []}}), (True, {})],
)
def test_pi_resume_cannot_change_workspace_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    saved: bool,
    requested: dict[str, Any],
) -> None:
    from clauz3.sessions.native_adapter import session_path

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path))
    identifier = "22222222-2222-4222-8222-222222222222"
    session_path(identifier).write_text(
        json.dumps(
            {
                "agent": "pi",
                "cwd": str(tmp_path),
                "restricted": True,
                "workspace_edit": saved,
                "native_id": "old",
            }
        )
    )

    async def check() -> None:
        adapter = NativeAdapter("pi", "unused")
        try:
            params: dict[str, Any] = {
                "sessionId": identifier,
                "cwd": str(tmp_path),
                "_meta": {"clauz3": requested},
            }
            with pytest.raises(ValueError, match="change Pi confinement mode"):
                await adapter.start(params, resume=True)
            assert adapter.process is None
        finally:
            await adapter.close()

    asyncio.run(check())


def test_workspace_edit_session_parameters_carry_the_editor_rules(
    tmp_path: Path,
) -> None:
    from clauz3.sessions.chat import ChatConfig, session_parameters

    rules = {"dirs": [".git"], "files": ["Justfile"], "moduleSuffixes": [".py"]}
    config = ChatConfig(
        agent="pi",
        command=["pi"],
        cwd=str(tmp_path),
        bridge=["python", "-m", "clauz3.sessions.tools", "--protected-snapshot", "s"],
        runner_env={},
        status_file=str(tmp_path / "runs.json"),
        workspace_edit=rules,
    )
    meta = session_parameters(config)["_meta"]["clauz3"]
    assert meta["workspace_edit"] == rules
    assert "read_file, write_file and edit_file" in meta["instructions"]
    plain = session_parameters(config.model_copy(update={"workspace_edit": None}))
    assert "workspace_edit" not in plain["_meta"]["clauz3"]
    assert "write_file" not in plain["_meta"]["clauz3"]["instructions"]


def test_installed_pi_attests_the_workspace_editor_through_native_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("Optional pinned Pi runtime is not installed")
    try:
        providers.pi_sdk(executable)
    except ValueError:
        pytest.skip("Optional pinned Pi runtime is not installed")
    from clauz3.sessions.native_adapter import session_path
    from clauz3.sessions.protected import editor_rules

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    # A literal key makes a model available; no request is sent without a prompt.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    project = tmp_path / "project"
    project.mkdir()

    async def check() -> None:
        assert executable is not None
        adapter = NativeAdapter("pi", executable)
        try:
            result = await adapter.start(
                {
                    "cwd": str(project),
                    "_meta": {
                        "clauz3": {
                            "instructions": "Use the Clauz3 bridge.",
                            "workspace_edit": editor_rules(project),
                        }
                    },
                    "mcpServers": [
                        {
                            "name": "clauz3",
                            "command": sys.executable,
                            "args": ["-P", "-m", "clauz3.sessions.tools", str(project)],
                            "env": [],
                        }
                    ],
                },
                resume=False,
            )
            state = json.loads(session_path(result["sessionId"]).read_text())
            assert state["restricted"] is True
            assert state["workspace_edit"] is True
        finally:
            await adapter.close()

    asyncio.run(check())


def test_installed_pi_must_attest_every_editor_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = shutil.which("pi")
    if executable is None:
        pytest.skip("Optional pinned Pi runtime is not installed")
    try:
        providers.pi_sdk(executable)
    except ValueError:
        pytest.skip("Optional pinned Pi runtime is not installed")
    from clauz3.sessions import native_adapter
    from clauz3.sessions.protected import editor_rules

    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    # Expect fewer tools than Pi will attest: the exact comparison must fail.
    monkeypatch.setattr(native_adapter, "PI_EDITOR_TOOLS", ["read_file"])
    project = tmp_path / "project"
    project.mkdir()

    async def check() -> None:
        assert executable is not None
        adapter = NativeAdapter("pi", executable)
        try:
            with pytest.raises(ValueError, match="exact Clauz3 tool allowlist"):
                await adapter.start(
                    {
                        "cwd": str(project),
                        "_meta": {"clauz3": {"workspace_edit": editor_rules(project)}},
                        "mcpServers": [
                            {
                                "name": "clauz3",
                                "command": sys.executable,
                                "args": [
                                    "-P",
                                    "-m",
                                    "clauz3.sessions.tools",
                                    str(project),
                                ],
                                "env": [],
                            }
                        ],
                    },
                    resume=False,
                )
            assert not list((tmp_path / "home/native-sessions").glob("*.json"))
        finally:
            await adapter.close()

    asyncio.run(check())


def test_editor_rules_cover_what_the_snapshot_protects(tmp_path: Path) -> None:
    from clauz3.sessions.protected import editor_rules

    project = (tmp_path / "project").resolve()
    (project / "src" / "mydomain" / "trusted").mkdir(parents=True)
    (project / ".clauz3" / "cz3tools").mkdir(parents=True)
    (project / ".clauz3" / "cz3tools" / "mydomain").symlink_to(
        project / "src" / "mydomain"
    )
    rules = editor_rules(project)
    assert "src/mydomain" in rules["dirs"]


def test_editor_rules_keep_missing_git_paths_as_folders_and_stay_small(
    tmp_path: Path,
) -> None:
    from clauz3.sessions.protected import editor_rules

    project = (tmp_path / "project").resolve()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(
        ["git", "-C", str(project), "config", "core.hooksPath", ".githooks"],
        check=True,
    )
    layers = project / ".clauz3" / "cz3tools" / "big" / "trusted"
    layers.mkdir(parents=True)
    for n in range(200):
        (layers / f"m{n}.py").write_text("")
    rules = editor_rules(project)
    assert ".githooks" in rules["dirs"]
    # Files under a folder rule are not listed one by one.
    assert not any(path.startswith(".clauz3/") for path in rules["files"])
    assert len(json.dumps(rules)) < 4000


def test_editor_rules_cover_the_targets_of_file_symlinks(tmp_path: Path) -> None:
    from clauz3.sessions.protected import editor_rules

    project = (tmp_path / "project").resolve()
    (project / "src" / "x").mkdir(parents=True)
    (project / "src" / "x" / "effects.py").write_text("X = 1\n")
    (project / "src" / "app.py").write_text("")
    trusted = project / ".clauz3" / "cz3tools" / "x" / "trusted"
    trusted.mkdir(parents=True)
    (trusted / "effects.py").symlink_to(project / "src" / "x" / "effects.py")
    (project / "main.py").symlink_to(project / "src" / "app.py")
    rules = editor_rules(project)
    assert "src/x/effects.py" in rules["files"]
    assert "src/app.py" in rules["files"]


def test_editor_rules_follow_the_snapshot_for_link_targets(tmp_path: Path) -> None:
    from clauz3.sessions.protected import editor_rules

    project = (tmp_path / "project").resolve()
    (project / "src" / "data").mkdir(parents=True)
    # A dangling protected link: its target could be created.
    (project / "main.py").symlink_to(project / "src" / "app.py")
    # A generic top-level link to a non-package folder is not followed by
    # the snapshot, so the editor does not protect its target either.
    (project / "data").symlink_to(project / "src" / "data")
    rules = editor_rules(project)
    assert "src/app.py" in rules["files"]
    assert "src/data" not in rules["dirs"]


def test_restricted_pi_is_required_for_workspace_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path))

    async def check() -> None:
        adapter = NativeAdapter("pi", "unused")
        try:
            params: dict[str, Any] = {
                "cwd": str(tmp_path),
                "_meta": {
                    "clauz3": {
                        "unrestricted": True,
                        "workspace_edit": {"dirs": [], "files": []},
                    }
                },
            }
            with pytest.raises(ValueError, match="needs restricted Pi"):
                await adapter.start(params, resume=False)
            assert adapter.process is None
        finally:
            await adapter.close()

    asyncio.run(check())
