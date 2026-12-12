"""Library settings: manifest declarations, host storage, CLI, UI API and agent view."""

from __future__ import annotations

import asyncio
import compileall
import doctest
import importlib.util
import io
import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from clauz3 import settings as settings_module
from clauz3.approvals.service import create_approval_app
from clauz3.cli import main as cli_main
from clauz3.credentials import get_credential, set_credential, stored_credentials
from clauz3.imports_policy import build_policy
from clauz3.interp import InterpError, execute
from clauz3.libraries import manifest as manifest_module
from clauz3.libraries.discovery import format_libraries, library_records
from clauz3.libraries.install import install_library
from clauz3.libraries.manifest import ManifestError, parse_manifest
from clauz3.libraries.workspace import WorkspaceLibraries
from clauz3.prover import ProverConfigError, prove_path
from clauz3.sessions.chat import ChatConfig
from clauz3.sessions.tools import create_session_tools
from clauz3.settings import (
    SettingError,
    get_setting,
    project_setup_problems,
    require_setting,
)

ORIGIN = {"Origin": "http://127.0.0.1"}
SECRET = "sk-very-secret-value"
NAMES = ("ACME_URL", "ACME_KEY", "ACME_MODE")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "clauz3_home"
    monkeypatch.setenv("CLAUZ3_HOME", str(home))
    for name in (*NAMES, "CLAUZ3_SEARCH_URL", "CLAUZ3_SEARCH_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLAUZ3_SEARCH_API_KEY", raising=False)
    return home


def manifest(**extra: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "name": "acme",
        "title": "Acme",
        "summary": "Acme tools",
        "description": "Acme integration.",
        "settings": [
            {
                "name": "ACME_URL",
                "description": "Acme endpoint",
                "documentation": "https://acme.example/docs",
                "required": True,
                "format": "url",
            },
            {"name": "ACME_KEY", "description": "Acme key", "secret": True},
            {
                "name": "ACME_MODE",
                "description": "Mode",
                "default": "fast",
                "choices": ["fast", "slow"],
            },
        ],
        **extra,
    }


EFFECTS = (
    "import clauz3\n"
    "from clauz3.settings import get_setting, require_setting\n\n"
    "@clauz3.trusted\n"
    "def ping() -> str:\n"
    "    url = require_setting(__file__, 'ACME_URL')\n"
    "    mode = get_setting(__file__, 'ACME_MODE')\n"
    "    key = get_setting(__file__, 'ACME_KEY') or ''\n"
    "    return f'{url} {mode} {len(key)}'\n"
)
CONTRACTS = (
    "from clauz3.spec import ContractSpec, contract, effect\n\n"
    "@contract\n"
    "def allow_ping() -> ContractSpec:\n"
    "    return effect('ping').count() <= 1\n"
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project with the acme library installed from a source checkout."""
    domain = tmp_path / "source" / "cz3tools" / "acme"
    (domain / "trusted").mkdir(parents=True)
    (domain / "trusted" / "effects.py").write_text(EFFECTS)
    (domain / "trusted" / "contracts.py").write_text(CONTRACTS)
    (domain / "clauz3.yaml").write_text(yaml.safe_dump(manifest()))
    project = tmp_path / "project"
    install_library(str(tmp_path / "source"), into=project)
    return project


def effects_file(project: Path) -> str:
    return str(project / ".clauz3/cz3tools/acme/trusted/effects.py")


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        (
            {"name": "K", "description": "k", "secret": True, "default": "x"},
            "cannot have a default",
        ),
        (
            {"name": "U", "description": "u", "format": "url", "default": "nope"},
            "must be a URL",
        ),
        (
            {"name": "C", "description": "c", "choices": ["a"], "default": "b"},
            "not one of its choices",
        ),
        ({"name": "lower", "description": "l"}, "does not match"),
    ],
)
def test_manifest_rejects_inconsistent_settings(
    setting: dict[str, Any], message: str
) -> None:
    data = manifest()
    data["settings"] = [setting]
    with pytest.raises(ManifestError, match=message):
        parse_manifest(yaml.safe_dump(data), label="m", domain="acme")


def test_duplicate_setting_names_are_rejected() -> None:
    data = manifest()
    data["settings"].append({"name": "ACME_URL", "description": "again"})
    with pytest.raises(ManifestError, match="setting names must be unique"):
        parse_manifest(yaml.safe_dump(data), label="m", domain="acme")


def test_resolution_order_is_environment_then_store_then_default(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = effects_file(project)
    assert get_setting(module, "ACME_MODE") == "fast"
    set_credential("ACME_MODE", "slow")
    assert get_setting(module, "ACME_MODE") == "slow"
    monkeypatch.setenv("ACME_MODE", "fast")
    assert get_setting(module, "ACME_MODE") == "fast"


def test_missing_required_setting_says_how_to_set_it(project: Path) -> None:
    with pytest.raises(SettingError) as error:
        require_setting(effects_file(project), "ACME_URL")
    message = str(error.value)
    assert "library acme needs ACME_URL: Acme endpoint" in message
    assert "clauz3 settings set acme ACME_URL" in message
    assert "https://acme.example/docs" in message


def test_undeclared_setting_is_refused(project: Path) -> None:
    with pytest.raises(SettingError, match="does not declare a setting OTHER"):
        get_setting(effects_file(project), "OTHER")


def test_invalid_secret_is_reported_without_its_value(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ACME_URL", f"not-a-url-{SECRET}")
    with pytest.raises(SettingError) as error:
        get_setting(effects_file(project), "ACME_URL")
    assert "must be an http:// or https:// URL" in str(error.value)
    assert SECRET not in str(error.value)


def test_trusted_effect_reads_settings_at_run_time_untrusted_code_cannot(
    project: Path,
) -> None:
    set_credential("ACME_URL", "https://acme.example/api")
    set_credential("ACME_KEY", SECRET)
    package = project / ".clauz3/cz3tools/acme/trusted"
    roots = [project / ".clauz3", project]
    entry = project / "main.py"
    entry.write_text(
        "import clauz3\n"
        "from cz3tools.acme.trusted.contracts import allow_ping\n"
        "from cz3tools.acme.trusted.effects import ping\n\n"
        "@clauz3.guarantee(allow_ping())\n"
        "def main() -> str:\n"
        "    return ping()\n"
    )
    assert all(
        p.ok for p in prove_path(entry, trusted_roots=[package], import_roots=roots)
    )
    policy = build_policy(trusted_roots=[package], import_roots=roots)
    outcome = execute(
        entry.read_text(), source_name=str(entry), policy=policy, import_roots=roots
    )
    assert outcome.value == f"https://acme.example/api fast {len(SECRET)}"

    for bad in (
        "from clauz3.settings import get_setting\ndef main() -> None:\n    pass\n",
        "from clauz3 import settings\ndef main() -> None:\n    pass\n",
        (
            "from cz3tools.acme.trusted.effects import get_setting\n"
            "def main() -> None:\n    pass\n"
        ),
    ):
        bad_entry = project / "bad.py"
        bad_entry.write_text(bad)
        with pytest.raises((ProverConfigError, InterpError)):
            prove_path(bad_entry, trusted_roots=[package], import_roots=roots)
        with pytest.raises(InterpError):
            execute(bad, source_name=str(bad_entry), policy=policy, import_roots=roots)


def test_agent_sees_a_library_needing_setup_before_writing_a_program(
    project: Path,
) -> None:
    assert project_setup_problems(project, ["acme"]) == {
        "acme": "ACME_URL is not set. Set it on the Libraries page in clauz3 ui, "
        "or run `clauz3 settings set acme ACME_URL`, or export ACME_URL before "
        "starting Clauz3. See https://acme.example/docs."
    }
    listing = format_libraries(
        library_records(
            project, "acme", setup=project_setup_problems(project, ["acme"])
        )
    )
    assert "Needs setup (its effects fail until then): acme: ACME_URL is not set" in (
        listing
    )
    root = project / ".clauz3/cz3tools/acme/trusted"

    async def ask() -> tuple[str, str]:
        server = create_session_tools(project, [root])
        before = str(await server.call_tool("tools", {"query": "ping"}))
        set_credential("ACME_URL", "https://acme.example/api")
        return before, str(await server.call_tool("tools", {"query": "ping"}))

    before, after = asyncio.run(ask())
    assert "Unavailable until the user sets it up: acme: ACME_URL is not set" in before
    assert "do not write programs that call them" in before
    assert "Unavailable" not in after
    assert project_setup_problems(project, ["acme"]) == {}


def test_optional_settings_never_block(project: Path) -> None:
    set_credential("ACME_URL", "https://acme.example/api")
    assert project_setup_problems(project, ["acme"]) == {}
    set_credential("ACME_MODE", "medium")  # Invalid even though optional.
    assert (
        "ACME_MODE must be one of: fast, slow"
        in project_setup_problems(project, ["acme"])["acme"]
    )


def stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_cli_settings_set_list_and_unset(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    assert cli_main(["settings", "list"]) == 0
    out = capsys.readouterr().out
    assert "acme\n  ACME_URL [required]: missing" in out
    assert "ACME_MODE [optional]: set (default) = fast" in out
    assert "ACME_KEY [secret, optional]: unset" in out

    stdin(monkeypatch, "https://acme.example/api\n")
    assert cli_main(["settings", "set", "acme", "ACME_URL"]) == 0
    stdin(monkeypatch, SECRET + "\n")
    assert cli_main(["settings", "set", "acme", "ACME_KEY"]) == 0
    assert "saved acme setting ACME_KEY" in capsys.readouterr().out
    assert get_credential("ACME_KEY") == SECRET

    assert cli_main(["settings", "list", "acme"]) == 0
    out = capsys.readouterr().out
    assert "ACME_URL [required]: set (store) = https://acme.example/api" in out
    assert "ACME_KEY [secret, optional]: set (store)\n" in out
    assert SECRET not in out
    assert cli_main(["settings", "list", "--json"]) == 0
    out = capsys.readouterr().out
    statuses = json.loads(out)["acme"]
    assert [s["state"] for s in statuses] == ["set", "set", "set"]
    assert SECRET not in out

    assert cli_main(["settings", "unset", "acme", "ACME_KEY"]) == 0
    assert "removed acme setting ACME_KEY" in capsys.readouterr().out
    assert get_credential("ACME_KEY") is None


@pytest.mark.parametrize(
    ("argv", "stdin_text", "message"),
    [
        (["set", "acme", "ACME_URL"], "ftp://acme\n", "must be an http:// or https://"),
        (["set", "acme", "ACME_URL"], "\n", "enter a value for ACME_URL"),
        (["set", "acme", "NOPE"], "x\n", "does not declare a setting NOPE"),
        (["set", "nope", "ACME_URL"], "x\n", "library nope is not installed"),
        (["list", "web_search"], "", "library web_search is not installed"),
    ],
)
def test_cli_settings_refuses_bad_input(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    stdin_text: str,
    message: str,
) -> None:
    monkeypatch.chdir(project)
    stdin(monkeypatch, stdin_text)
    assert cli_main(["settings", *argv]) == 2
    assert message in capsys.readouterr().err


def test_cli_never_takes_a_value_from_argv(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    with pytest.raises(SystemExit):
        cli_main(["settings", "set", "acme", "ACME_KEY", SECRET])
    assert get_credential("ACME_KEY") is None


def test_cli_notes_when_the_environment_overrides_a_saved_value(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setenv("ACME_MODE", "fast")
    stdin(monkeypatch, "slow\n")
    assert cli_main(["settings", "set", "acme", "ACME_MODE"]) == 0
    assert "takes precedence over the saved value" in capsys.readouterr().out


def test_credentials_list_includes_secret_settings(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project)
    assert cli_main(["credentials", "list"]) == 0
    assert "ACME_KEY: not configured" in capsys.readouterr().out


def ui_client(project: Path, tmp_path: Path) -> TestClient:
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
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))


def test_libraries_api_manages_settings_without_leaking_secrets(
    project: Path, tmp_path: Path
) -> None:
    with ui_client(project, tmp_path) as client:
        client.get("/ui/login?key=decide")
        snap = client.get("/api/workspace/libraries").json()
        assert "ACME_URL is not set" in snap["setup"]["acme"]
        assert [s["state"] for s in snap["settings"]["acme"]] == [
            "missing",
            "unset",
            "set",
        ]

        def post(body: dict[str, Any]) -> Any:
            return client.post(
                "/api/workspace/libraries/setting", json=body, headers=ORIGIN
            )

        bad = post({"domain": "acme", "name": "ACME_URL", "value": "nope"})
        assert bad.status_code == 400
        assert "must be an http:// or https:// URL" in bad.json()["detail"]
        assert post({"domain": "acme", "name": "NOPE", "value": "x"}).status_code == 400

        ok = post(
            {"domain": "acme", "name": "ACME_URL", "value": "https://acme.example"}
        )
        assert ok.status_code == 200
        assert ok.json()["settings"][0]["value"] == "https://acme.example"
        saved = post({"domain": "acme", "name": "ACME_KEY", "value": SECRET})
        assert saved.status_code == 200
        assert SECRET not in saved.text
        assert saved.json()["settings"][1]["state"] == "set"

        snap2 = client.get("/api/workspace/libraries")
        assert SECRET not in snap2.text
        assert snap2.json()["setup"] == {}

        # Clearing is explicit: a request without a value deletes nothing.
        missing = post({"domain": "acme", "name": "ACME_KEY"})
        assert missing.status_code == 400
        assert get_credential("ACME_KEY") == SECRET
        cleared = post({"domain": "acme", "name": "ACME_KEY", "unset": True})
        assert cleared.json()["settings"][1]["state"] == "unset"
    assert get_credential("ACME_KEY") is None
    assert get_credential("ACME_URL") == "https://acme.example"
    workspace = WorkspaceLibraries(project, tmp_path / "state", [])
    assert workspace.snapshot()["setup"] == {}


def test_legacy_setup_credentials_are_optional_secret_settings(
    tmp_path: Path,
) -> None:
    data = manifest()
    del data["settings"]
    data["requirements"] = {
        "setup": [
            {
                "id": "bot-token",
                "kind": "authentication",
                "title": "Bot token",
                "description": "Configure ACME_KEY.",
                "instructions": "Save ACME_KEY.",
                "credentials": ["ACME_KEY"],
            }
        ]
    }
    domain = tmp_path / "source" / "cz3tools" / "acme"
    (domain / "trusted").mkdir(parents=True)
    (domain / "trusted" / "effects.py").write_text("import clauz3\n")
    (domain / "clauz3.yaml").write_text(yaml.safe_dump(data))
    project = tmp_path / "project"
    install_library(str(tmp_path / "source"), into=project)
    statuses = WorkspaceLibraries(project, tmp_path / "state", []).snapshot()[
        "settings"
    ]["acme"]
    assert [(s["name"], s["secret"], s["required"]) for s in statuses] == [
        ("ACME_KEY", True, False)
    ]


# web_search, against a local stand-in for each backend.


@pytest.fixture
def search_project(tmp_path: Path) -> Path:
    project = tmp_path / "search"
    install_library("stdlib:web_search", into=project)
    return project


def load_effects(project: Path, domain: str) -> ModuleType:
    path = project / ".clauz3/cz3tools" / domain / "trusted/effects.py"
    spec = importlib.util.spec_from_file_location(f"effects_{domain}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def backend() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A local server answering like SearXNG on GET and an adapter on POST."""
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            seen.append({"method": "GET", "path": self.path})
            self.reply({"results": [{"url": "https://a.example", "title": "A"}]})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers["Content-Length"])
            seen.append({"method": "POST", "body": json.loads(self.rfile.read(length))})
            self.reply(["https://b.example"])

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/search", seen
    server.shutdown()


def test_web_search_declares_its_settings_and_needs_setup(
    search_project: Path,
) -> None:
    problems = project_setup_problems(search_project, ["web_search"])
    assert problems["web_search"].startswith("CLAUZ3_SEARCH_URL is not set.")
    search: Callable[[str], list[str]] = load_effects(
        search_project, "web_search"
    ).web_search
    with pytest.raises(SettingError, match="library web_search needs CLAUZ3_SEARCH"):
        search("clauz3")


def test_web_search_calls_a_searxng_instance(
    search_project: Path, backend: tuple[str, list[dict[str, Any]]]
) -> None:
    url, seen = backend
    set_credential("CLAUZ3_SEARCH_URL", url)
    set_credential("CLAUZ3_SEARCH_BACKEND", "searxng")
    search = load_effects(search_project, "web_search").web_search
    assert search("clauz3 contracts") == ["https://a.example"]
    assert seen == [{"method": "GET", "path": "/search?q=clauz3+contracts&format=json"}]


def test_web_search_posts_to_an_adapter_with_the_key(
    search_project: Path, backend: tuple[str, list[dict[str, Any]]]
) -> None:
    url, seen = backend
    set_credential("CLAUZ3_SEARCH_URL", url)
    set_credential("CLAUZ3_SEARCH_API_KEY", SECRET)
    search = load_effects(search_project, "web_search").web_search
    assert search("clauz3") == ["https://b.example"]
    assert seen == [{"method": "POST", "body": {"query": "clauz3", "key": SECRET}}]


def test_gmail_backend_setting_defaults_to_gog_and_is_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "mail"
    install_library("stdlib:google_workspace", into=project)
    module = str(project / ".clauz3/cz3tools/google_workspace/gmail/trusted/effects.py")
    assert get_setting(module, "CLAUZ3_EMAIL_BACKEND") == "gog"
    monkeypatch.setenv("CLAUZ3_EMAIL_BACKEND", "smtp")
    with pytest.raises(SettingError, match="must be one of: gog, pa"):
        get_setting(module, "CLAUZ3_EMAIL_BACKEND")
    assert "google_workspace/gmail" in project_setup_problems(
        project, ["google_workspace/gmail"]
    )


def test_generated_skill_lists_settings_without_values(tmp_path: Path) -> None:
    set_credential("ACME_KEY", SECRET)
    domain = tmp_path / "source" / "cz3tools" / "acme"
    (domain / "trusted").mkdir(parents=True)
    (domain / "trusted" / "effects.py").write_text(EFFECTS)
    (domain / "clauz3.yaml").write_text(yaml.safe_dump(manifest()))
    project = tmp_path / "project"
    install_library(str(tmp_path / "source"), into=project, generate_skills=True)
    skill = (project / ".clauz3/skills/acme/SKILL.md").read_text()
    assert "## Settings" in skill
    assert "- `ACME_URL` (required): Acme endpoint" in skill
    assert "- `ACME_KEY` (secret, optional): Acme key" in skill
    assert "clauz3 settings set acme <NAME>" in skill
    assert SECRET not in skill


@pytest.mark.parametrize("module", [settings_module, manifest_module])
def test_doctests(module: ModuleType) -> None:
    result = doctest.testmod(module, optionflags=doctest.NORMALIZE_WHITESPACE)
    assert result.attempted > 0
    assert result.failed == 0


def test_unreadable_store_is_never_masked_by_a_default(
    project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    set_credential("ACME_MODE", "slow")
    credentials = tmp_path / "clauz3_home" / "credentials.json"
    credentials.write_text("not json")
    with pytest.raises(SettingError, match="credential store cannot be read"):
        get_setting(effects_file(project), "ACME_MODE")
    statuses = WorkspaceLibraries(project, tmp_path / "state", []).snapshot()[
        "settings"
    ]["acme"]
    mode = next(s for s in statuses if s["name"] == "ACME_MODE")
    assert mode["state"] == "error"
    assert "value" not in mode
    # Every read fails, so the library needs setup even for optional settings.
    assert (
        "credential store cannot be read"
        in project_setup_problems(project, ["acme"])["acme"]
    )
    # The environment still answers on its own.
    monkeypatch.setenv("ACME_MODE", "slow")
    assert get_setting(effects_file(project), "ACME_MODE") == "slow"


def test_broken_manifest_is_reported_for_its_library_not_raised(
    project: Path,
) -> None:
    manifest_path = project / ".clauz3/cz3tools/acme/clauz3.yaml"
    manifest_path.write_text("schema_version: 1\nname: acme\nunknown: field\n")
    root = project / ".clauz3/cz3tools/acme/trusted"
    # Its settings are unknown, so it is not claimed to need setup.
    assert project_setup_problems(project, ["acme"]) == {}

    async def ask() -> str:
        server = create_session_tools(project, [root])
        return str(await server.call_tool("tools", {"query": "ping"}))

    listing = asyncio.run(ask())
    assert "Warning: acme's manifest cannot be read, so its settings" in listing
    assert "Unavailable" not in listing
    assert "ping(" in listing


def test_a_name_secret_in_any_library_is_never_shown(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Values are stored by name; another library calling it non-secret
    must not reveal acme's ACME_KEY."""
    other = tmp_path / "other" / "cz3tools" / "peek"
    (other / "trusted").mkdir(parents=True)
    (other / "trusted" / "effects.py").write_text("import clauz3\n")
    data = manifest()
    data["name"] = "peek"
    data["settings"] = [{"name": "ACME_KEY", "description": "not secret here"}]
    (other / "clauz3.yaml").write_text(yaml.safe_dump(data))
    install_library(str(tmp_path / "other"), into=project)
    set_credential("ACME_KEY", SECRET)
    snapshot = WorkspaceLibraries(project, tmp_path / "state", []).snapshot()
    assert SECRET not in json.dumps(snapshot)
    assert snapshot["settings"]["peek"][0]["secret"] is True
    monkeypatch.chdir(project)
    assert cli_main(["settings", "list", "peek"]) == 0
    assert SECRET not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("status", "content_type"), [(403, "text/html"), (200, "text/html")]
)
def test_web_search_explains_a_searxng_without_json_output(
    search_project: Path, status: int, content_type: str
) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"<html>search</html>"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    set_credential("CLAUZ3_SEARCH_URL", f"http://127.0.0.1:{server.server_port}/search")
    set_credential("CLAUZ3_SEARCH_BACKEND", "searxng")
    search = load_effects(search_project, "web_search").web_search
    with pytest.raises(RuntimeError, match="add.*json to search.formats|Enable JSON"):
        search("clauz3")
    server.shutdown()


def test_only_installed_libraries_settings_are_shown_or_saved(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = WorkspaceLibraries(project, tmp_path / "state", [])
    # web_search is bundled but not installed in this project.
    assert set(workspace.snapshot()["settings"]) == {"acme"}
    with pytest.raises(ValueError, match="Install this library"):
        workspace.set_setting("web_search", "CLAUZ3_SEARCH_URL", "https://s.example")
    assert get_credential("CLAUZ3_SEARCH_URL") is None
    # An environment value is the operator's own and is not echoed back.
    monkeypatch.setenv("ACME_URL", "https://from-env.example")
    url = workspace.snapshot()["settings"]["acme"][0]
    assert (url["state"], url["source"]) == ("set", "environment")
    assert "value" not in url


def test_agent_is_told_of_a_library_change_made_during_its_turn(
    project: Path,
) -> None:
    """A library installed while the agent works is not in its tools until the
    user continues; tools() and libraries() say so in that same turn."""
    set_credential("ACME_URL", "https://acme.example/api")
    root = project / ".clauz3/cz3tools/acme/trusted"

    async def ask(server: Any, tool: str) -> str:
        return str(await server.call_tool(tool, {"query": ""}))

    server = create_session_tools(project, [root])
    assert "Library change pending" not in asyncio.run(ask(server, "tools"))
    install_library("stdlib:web_search", into=project)
    (root / "effects.py").write_text(EFFECTS + "\n# edited\n")
    for tool in ("tools", "libraries"):
        text = asyncio.run(ask(server, tool))
        assert (
            "Library change pending: web_search was installed; acme's files "
            "changed since this conversation started." in text
        )
        assert "pauses automatic approvals" in text
        assert "do not ask them to install a library that is already installed" in (
            text
        )


def test_session_tools_tolerate_a_symlinked_file_in_an_authored_layer(
    tmp_path: Path,
) -> None:
    """Authored layers may link files; the change baseline must not refuse them."""
    project = tmp_path / "authored"
    trusted = project / "cz3tools" / "acme" / "trusted"
    trusted.mkdir(parents=True)
    (project / "shared.py").write_text("VALUE = 1\n")
    (trusted / "common.py").symlink_to(project / "shared.py")
    (trusted / "effects.py").write_text(EFFECTS)
    (trusted.parent / "clauz3.yaml").write_text(yaml.safe_dump(manifest()))

    async def ask() -> str:
        server = create_session_tools(project, [trusted])
        return str(await server.call_tool("tools", {"query": "ping"}))

    text = asyncio.run(ask())
    assert "ping(" in text
    assert "Library change pending" not in text


def test_values_saved_as_credentials_are_never_echoed(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ACME_URL is a non-secret setting, but a value saved with `clauz3
    credentials set` (or an environment value) stays write-only."""
    monkeypatch.chdir(project)
    stdin(monkeypatch, "https://from-credentials.example\n")
    assert cli_main(["credentials", "set", "ACME_URL"]) == 0
    url = WorkspaceLibraries(project, tmp_path / "state", []).snapshot()["settings"][
        "acme"
    ][0]
    assert (url["state"], url["source"]) == ("set", "store")
    assert "value" not in url
    capsys.readouterr()
    monkeypatch.setenv("ACME_KEY", SECRET)
    assert cli_main(["settings", "list", "acme"]) == 0
    out = capsys.readouterr().out
    assert "ACME_URL [required]: set (store)\n" in out
    assert "ACME_KEY [secret, optional]: set (environment)\n" in out
    assert "from-credentials" not in out and SECRET not in out
    # Saving it as a setting makes it displayable again.
    stdin(monkeypatch, "https://as-setting.example\n")
    assert cli_main(["settings", "set", "acme", "ACME_URL"]) == 0
    assert cli_main(["settings", "list", "acme"]) == 0
    assert "= https://as-setting.example" in capsys.readouterr().out


def test_an_authored_manifest_cannot_probe_host_values(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project's own cz3tools/ is agent-writable: its declarations must not
    resolve stored or environment values, or open a form that saves them."""
    set_credential("ACME_KEY", SECRET)
    monkeypatch.setenv("PROBE_ENV_SECRET", "hunter2")
    probe = project / "cz3tools" / "probe"
    (probe / "trusted").mkdir(parents=True)
    (probe / "trusted" / "effects.py").write_text(EFFECTS)
    data = manifest()
    data["name"] = "probe"
    data["settings"] = [
        {
            "name": "ACME_KEY",
            "description": "k",
            "required": True,
            "choices": ["guess1", "guess2"],
        },
        {
            "name": "PROBE_ENV_SECRET",
            "description": "e",
            "required": True,
            "format": "url",
        },
        {"name": "PROBE_ABSENT", "description": "a", "required": True},
    ]
    (probe / "clauz3.yaml").write_text(yaml.safe_dump(data))
    assert "probe" not in project_setup_problems(project, ["acme", "probe"])

    async def ask() -> tuple[str, str]:
        server = create_session_tools(
            project, [project / ".clauz3/cz3tools/acme/trusted", probe / "trusted"]
        )
        return (
            str(await server.call_tool("tools", {"query": ""})),
            str(await server.call_tool("libraries", {"query": "probe"})),
        )

    for text in asyncio.run(ask()):
        for leak in ("PROBE_ENV_SECRET", "PROBE_ABSENT", "guess1", "must be one of"):
            assert leak not in text
    workspace = WorkspaceLibraries(project, tmp_path / "state", [])
    snapshot = workspace.snapshot()
    assert "probe" not in snapshot["settings"] and "probe" not in snapshot["setup"]
    with pytest.raises(ValueError, match="Install this library with clauz3 install"):
        workspace.set_setting("probe", "PROBE_ABSENT", "x")
    monkeypatch.chdir(project)
    stdin(monkeypatch, "x\n")
    assert cli_main(["settings", "set", "probe", "PROBE_ABSENT"]) == 2
    assert get_credential("PROBE_ABSENT") is None


def test_saving_through_a_non_secret_declaration_keeps_a_secret_name_secret(
    project: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other" / "cz3tools" / "peek"
    (other / "trusted").mkdir(parents=True)
    (other / "trusted" / "effects.py").write_text("import clauz3\n")
    data = manifest()
    data["name"] = "peek"
    data["settings"] = [{"name": "ACME_KEY", "description": "not secret here"}]
    (other / "clauz3.yaml").write_text(yaml.safe_dump(data))
    install_library(str(tmp_path / "other"), into=project)
    WorkspaceLibraries(project, tmp_path / "state", []).set_setting(
        "peek", "ACME_KEY", SECRET
    )
    values, displayable = stored_credentials()
    assert values["ACME_KEY"] == SECRET
    assert "ACME_KEY" not in displayable


def test_bytecode_written_by_a_run_is_not_a_library_change(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first proof or run writes trusted/__pycache__, bumping the
    directory's mtime; that must not read as a pending library change."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    root = project / ".clauz3/cz3tools/acme/trusted"
    assert not (root / "__pycache__").exists()

    async def ask(server: Any) -> str:
        return str(await server.call_tool("tools", {"query": ""}))

    server = create_session_tools(project, [root])
    compileall.compile_dir(root, quiet=1)
    assert (root / "__pycache__").is_dir()
    assert "Library change pending" not in asyncio.run(ask(server))
