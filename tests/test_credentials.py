"""Tests for Clauz3 credential store, CLI, UI endpoints, and trust boundary."""

from __future__ import annotations

import io
import json
import stat
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from fastapi.testclient import TestClient

from clauz3.approvals.service import create_approval_app
from clauz3.cli import main as cli_main
from clauz3.credentials import (
    MAX_CREDENTIAL_VALUE_BYTES,
    CredentialError,
    credential_status,
    credential_statuses,
    credentials_path,
    delete_credential,
    get_credential,
    require_credential,
    set_credential,
)
from clauz3.imports_policy import build_policy
from clauz3.interp import InterpError, execute
from clauz3.libraries.install import install_library
from clauz3.libraries.workspace import WorkspaceLibraries
from clauz3.prover import ProverConfigError, prove_path
from clauz3.sessions.chat import ChatConfig

ORIGIN = {"Origin": "http://127.0.0.1"}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "clauz3_home"
    monkeypatch.setenv("CLAUZ3_HOME", str(home))
    return home


def test_set_get_require_and_delete_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    assert get_credential("SLACK_BOT_TOKEN") is None
    assert credential_status("SLACK_BOT_TOKEN") == {
        "configured": False,
        "source": "none",
    }
    with pytest.raises(CredentialError, match="SLACK_BOT_TOKEN is not configured"):
        require_credential("SLACK_BOT_TOKEN", hint="needed for Slack")

    path = set_credential("SLACK_BOT_TOKEN", "  xoxb-secret-123  ")
    assert path == credentials_path()
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600
    assert get_credential("SLACK_BOT_TOKEN") == "xoxb-secret-123"
    assert require_credential("SLACK_BOT_TOKEN") == "xoxb-secret-123"
    assert credential_status("SLACK_BOT_TOKEN") == {
        "configured": True,
        "source": "store",
    }

    # Environment takes precedence when set, without overwriting the store.
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-from-env")
    assert get_credential("SLACK_BOT_TOKEN") == "xoxb-from-env"
    assert get_credential("SLACK_BOT_TOKEN", env_fallback=False) == "xoxb-secret-123"
    assert credential_status("SLACK_BOT_TOKEN") == {
        "configured": True,
        "source": "environment",
    }

    monkeypatch.delenv("SLACK_BOT_TOKEN")
    assert delete_credential("SLACK_BOT_TOKEN") is True
    assert delete_credential("SLACK_BOT_TOKEN") is False
    assert get_credential("SLACK_BOT_TOKEN") is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("lowercase", "x"),
        ("123_BAD", "x"),
        ("BAD-NAME", "x"),
        ("", "x"),
        ("SLACK_BOT_TOKEN", ""),
        ("SLACK_BOT_TOKEN", "   "),
        ("SLACK_BOT_TOKEN", "line1\nline2"),
    ],
)
def test_invalid_credential_names_and_values_rejected(name: str, value: str) -> None:
    with pytest.raises(CredentialError):
        set_credential(name, value)


def test_symlinked_credential_store_is_refused(
    tmp_path: Path, isolated_home: Path
) -> None:
    isolated_home.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"SLACK_BOT_TOKEN": "stolen"}\n')
    (isolated_home / "credentials.json").symlink_to(outside)

    with pytest.raises(CredentialError, match="symbolic link"):
        get_credential("SLACK_BOT_TOKEN")
    with pytest.raises(CredentialError, match="symbolic link"):
        set_credential("SLACK_BOT_TOKEN", "new-value")


def test_symlinked_default_data_directory_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUZ3_HOME")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    data = tmp_path / "data"
    real = tmp_path / "dotfiles" / "clauz3"
    data.mkdir()
    real.mkdir(parents=True)
    (data / "clauz3").symlink_to(real)
    monkeypatch.setenv("XDG_DATA_HOME", str(data))

    set_credential("SLACK_BOT_TOKEN", "xoxb-linked")

    assert get_credential("SLACK_BOT_TOKEN") == "xoxb-linked"
    assert (real / "credentials.json").is_file()


def test_cli_credentials_set_list_and_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("xoxb-stdin-secret\n"))
    assert cli_main(["credentials", "set", "SLACK_BOT_TOKEN"]) == 0
    out = capsys.readouterr().out
    assert "saved credential SLACK_BOT_TOKEN" in out
    assert "xoxb-stdin-secret" not in out
    assert get_credential("SLACK_BOT_TOKEN") == "xoxb-stdin-secret"

    assert cli_main(["credentials", "list"]) == 0
    list_out = capsys.readouterr().out
    assert "SLACK_BOT_TOKEN: configured (store)" in list_out
    assert "xoxb-stdin-secret" not in list_out

    assert cli_main(["credentials", "list", "--json"]) == 0
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["SLACK_BOT_TOKEN"] == {"configured": True, "source": "store"}
    assert "xoxb-stdin-secret" not in json.dumps(json_out)

    assert cli_main(["credentials", "unset", "SLACK_BOT_TOKEN"]) == 0
    assert "removed credential SLACK_BOT_TOKEN" in capsys.readouterr().out
    assert get_credential("SLACK_BOT_TOKEN") is None


def test_untrusted_code_cannot_import_or_access_credentials(tmp_path: Path) -> None:
    set_credential("SLACK_BOT_TOKEN", "xoxb-super-secret")
    package = tmp_path / "cz3tools" / "slack" / "trusted"
    package.mkdir(parents=True)
    (package / "effects.py").write_text(
        "import clauz3\n"
        "from clauz3.credentials import get_credential, require_credential\n\n"
        "@clauz3.trusted\n"
        "def ping() -> bool:\n"
        "    return require_credential('SLACK_BOT_TOKEN').startswith('xoxb-')\n"
    )
    (package / "contracts.py").write_text(
        "from clauz3.spec import ContractSpec, contract, effect\n\n"
        "@contract\n"
        "def allow_ping() -> ContractSpec:\n"
        "    return effect('ping').count() <= 1\n"
    )

    # 1. Trusted effect can call require_credential at runtime while proved clean.
    valid_entry = tmp_path / "valid.py"
    valid_entry.write_text(
        "import clauz3\n"
        "from cz3tools.slack.trusted.contracts import allow_ping\n"
        "from cz3tools.slack.trusted.effects import ping\n\n"
        "@clauz3.guarantee(allow_ping())\n"
        "def main() -> bool:\n"
        "    return ping()\n"
    )
    proofs = prove_path(valid_entry, trusted_roots=[package], import_roots=[tmp_path])
    assert all(p.ok for p in proofs)
    outcome = execute(
        valid_entry.read_text(),
        source_name=str(valid_entry),
        policy=build_policy(trusted_roots=[package], import_roots=[tmp_path]),
        import_roots=[tmp_path],
    )
    assert outcome.value is True

    # 2. Untrusted entry cannot import clauz3.credentials directly or via effects.
    for bad_source in (
        "import clauz3.credentials as creds\ndef main() -> None:\n    pass\n",
        "from clauz3 import credentials\ndef main() -> None:\n    pass\n",
        (
            "from clauz3.credentials import get_credential\n"
            "def main() -> None:\n    pass\n"
        ),
        (
            "from cz3tools.slack.trusted.effects import get_credential\n"
            "def main() -> None:\n    pass\n"
        ),
    ):
        bad_entry = tmp_path / "bad.py"
        bad_entry.write_text(bad_source)
        with pytest.raises((ProverConfigError, InterpError)):
            prove_path(bad_entry, trusted_roots=[package], import_roots=[tmp_path])
        with pytest.raises(InterpError):
            execute(
                bad_source,
                source_name=str(bad_entry),
                policy=build_policy(trusted_roots=[package], import_roots=[tmp_path]),
                import_roots=[tmp_path],
            )
    with pytest.raises(InterpError):
        execute(
            "import clauz3\n"
            "def main() -> None:\n"
            "    clauz3.credentials.get_credential('SLACK_BOT_TOKEN')\n",
            source_name=str(tmp_path / "attr.py"),
            policy=build_policy(trusted_roots=[package], import_roots=[tmp_path]),
            import_roots=[tmp_path],
        )


def test_workspace_libraries_api_manages_credentials_without_leaking_values(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    domain = source / "cz3tools" / "slack"
    (domain / "trusted").mkdir(parents=True)
    (domain / "trusted" / "effects.py").write_text("import clauz3\n")
    (domain / "clauz3.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "name": "slack",
                "title": "Slack",
                "summary": "Slack tools",
                "description": "Slack integration.",
                "requirements": {
                    "setup": [
                        {
                            "id": "slack-bot-token",
                            "kind": "authentication",
                            "title": "Bot token",
                            "description": "Configure SLACK_BOT_TOKEN.",
                            "instructions": "Save SLACK_BOT_TOKEN.",
                            "credentials": ["SLACK_BOT_TOKEN"],
                        }
                    ]
                },
            }
        )
    )
    project = tmp_path / "project"
    install_library(str(source), into=project, generate_skills=True)
    skill = (project / ".clauz3/skills/slack/SKILL.md").read_text()
    assert "`SLACK_BOT_TOKEN`" in skill

    config = ChatConfig(
        command=["true"],
        cwd=str(project),
        bridge=[],
        runner_env={},
        status_file=str(tmp_path / "runs.json"),
        manage_libraries=True,
    )
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=config
    )
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)
    ) as client:
        client.get("/ui/login?key=decide")
        snap = client.get("/api/workspace/libraries").json()
        assert snap["credentials"]["SLACK_BOT_TOKEN"] == {
            "configured": False,
            "source": "none",
        }

        res = client.post(
            "/api/workspace/libraries/credential",
            json={"name": "SLACK_BOT_TOKEN", "value": "xoxb-top-secret"},
            headers=ORIGIN,
        )
        assert res.status_code == 200
        body = cast(dict[str, Any], res.json())
        assert body == {
            "name": "SLACK_BOT_TOKEN",
            "status": {"configured": True, "source": "store"},
        }
        assert "xoxb-top-secret" not in res.text

        snap2 = client.get("/api/workspace/libraries")
        assert "xoxb-top-secret" not in snap2.text
        assert snap2.json()["credentials"]["SLACK_BOT_TOKEN"] == {
            "configured": True,
            "source": "store",
        }

        res_unset = client.post(
            "/api/workspace/libraries/credential",
            json={"name": "SLACK_BOT_TOKEN", "unset": True},
            headers=ORIGIN,
        )
        assert res_unset.status_code == 200
        assert res_unset.json()["status"] == {"configured": False, "source": "none"}
        assert credential_statuses(["SLACK_BOT_TOKEN"]) == {
            "SLACK_BOT_TOKEN": {"configured": False, "source": "none"}
        }
        assert WorkspaceLibraries(project, tmp_path / "state", []).snapshot()[
            "credentials"
        ]["SLACK_BOT_TOKEN"] == {"configured": False, "source": "none"}


def test_oversized_value_is_refused_and_store_stays_usable() -> None:
    set_credential("SLACK_BOT_TOKEN", "xoxb-small")
    with pytest.raises(CredentialError, match="longer than"):
        set_credential("HUGE_TOKEN", "x" * (MAX_CREDENTIAL_VALUE_BYTES + 1))
    assert get_credential("SLACK_BOT_TOKEN") == "xoxb-small"
    assert "HUGE_TOKEN" not in credential_statuses([])


@pytest.mark.parametrize(
    "contents",
    ["not json", '{"credentials": {"lower": "x"}}', '["a list"]'],
)
def test_unreadable_store_reports_error_status_instead_of_unconfigured(
    contents: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    status = credential_status("SLACK_BOT_TOKEN")
    assert status["configured"] is False
    assert status["source"] == "error"
    assert str(path) in status["error"]
    assert credential_statuses(["SLACK_BOT_TOKEN"]) == {"SLACK_BOT_TOKEN": status}
    with pytest.raises(CredentialError):
        get_credential("SLACK_BOT_TOKEN")
