"""Manifest-declared auth: schema, consent flows, the grant store and token access.

Every provider here is :class:`clauz3.auth.mock.MockProvider` on 127.0.0.1,
so the suite is offline and uses no real credentials.
"""

import doctest
import json
import shutil
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

import clauz3.auth.consent
import clauz3.auth.host
import clauz3.auth.oauth
import clauz3.auth.spec
import clauz3.auth.store
import clauz3.libraries.manifest
import clauz3.sessions.runs
from clauz3.auth import host as auth_host
from clauz3.auth.consent import CallbackResult, LocalCallbackReceiver
from clauz3.auth.host import Host, NotConnectedError
from clauz3.auth.mock import FollowPresenter, MockProvider, PastePresenter
from clauz3.auth.spec import AuthError, AuthSpec, auth_spec, specs_for, specs_in
from clauz3.auth.store import FileBackend, Grant, GrantStore, Secrets, StoreError
from clauz3.imports_policy import build_policy
from clauz3.interp import InterpError, execute
from clauz3.libraries.manifest import ManifestError, parse_manifest
from clauz3.prover import ProverConfigError, prove_path

ROOT = Path(__file__).resolve().parents[1]
NOTES = ROOT / "examples/notes-service"
AUTH_LIBRARY = ROOT / "src/clauz3/stdlib/auth"


@pytest.mark.parametrize(
    "module",
    [
        clauz3.auth.consent,
        clauz3.auth.host,
        clauz3.auth.oauth,
        clauz3.auth.spec,
        clauz3.auth.store,
        clauz3.libraries.manifest,
        clauz3.sessions.runs,
    ],
)
def test_doctests(module: ModuleType) -> None:
    result = doctest.testmod(module, optionflags=doctest.NORMALIZE_WHITESPACE)
    assert result.failed == 0


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "clauz3_home"
    monkeypatch.setenv("CLAUZ3_HOME", str(home))
    return home


@pytest.fixture
def provider() -> Iterator[MockProvider]:
    with MockProvider() as mock:
        yield mock


def _manifest(provider_url: str, **auth: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "name": "notes",
        "title": "Notes service",
        "summary": "Notes.",
        "description": "Notes.",
        "auth": {
            "service": "notes",
            "title": "Notes",
            "kind": "oauth",
            "oauth": {
                "authorization_url": f"{provider_url}/authorize",
                "token_url": f"{provider_url}/token",
                "revocation_url": f"{provider_url}/revoke",
                "registration_url": f"{provider_url}/register",
            },
            "scopes": [
                {
                    "name": "read",
                    "description": "See your notes.",
                    "provider_scopes": ["notes.read"],
                },
                {
                    "name": "write",
                    "description": "Add notes.",
                    "provider_scopes": ["notes.write"],
                    "includes": ["read"],
                },
            ],
            "effects": [
                {"effect": "list_notes", "scope": "read"},
                {"effect": "add_note", "scope": "write"},
            ],
            **auth,
        },
    }


def _spec(manifest: dict[str, Any]) -> AuthSpec:
    parsed = parse_manifest(yaml.safe_dump(manifest), label="test", domain="notes")
    spec = auth_spec(parsed)
    assert spec is not None
    return spec


def _token_auth(provider_url: str) -> dict[str, Any]:
    return {
        "kind": "token",
        "oauth": None,
        "token": {
            "instructions": "Create a personal token in Settings.",
            "documentation": "https://example.org/tokens",
            "validation_url": f"{provider_url}/me",
        },
        "scopes": [{"name": "read", "description": "Read budgets."}],
        "effects": [{"effect": "list_notes", "scope": "read"}],
    }


# Manifest schema -----------------------------------------------------------


def test_example_manifest_declares_oauth_scopes_and_effects() -> None:
    text = (NOTES / "cz3tools/notes/clauz3.yaml").read_text()
    spec = auth_spec(parse_manifest(text, label="notes", domain="notes"))
    assert spec is not None
    assert (spec.service, spec.kind) == ("notes", "oauth")
    assert spec.effects == {"list_notes": "read", "add_note": "write"}
    assert spec.closure(["write"]) == {"read", "write"}
    assert spec.provider_scopes(["write"]) == ["notes.read", "notes.write"]


def test_token_manifest_is_valid(provider: MockProvider) -> None:
    spec = _spec(_manifest(provider.url, **_token_auth(provider.url)))
    assert spec.kind == "token"
    assert spec.token is not None and spec.token.validation_url is not None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"kind": "token"}, "auth kind token needs a token section"),
        ({"token": {"instructions": "x"}}, "auth kind oauth must not have token"),
        (
            {"oauth": {"authorization_url": "https://a/x", "token_url": "https://a/t"}},
            "needs a public client_id or a registration_url",
        ),
        (
            {"effects": [{"effect": "list_notes", "scope": "admin"}]},
            "needs undeclared scope 'admin'",
        ),
        (
            {
                "effects": [
                    {"effect": "list_notes", "scope": "read"},
                    {"effect": "list_notes", "scope": "write"},
                ]
            },
            "listed once each",
        ),
        (
            {"scopes": [{"name": "read", "description": "r", "includes": ["x"]}]},
            "includes unknown scope 'x'",
        ),
        (
            {"scopes": [{"name": "read", "description": "r"}]},
            "needs provider_scopes",
        ),
        ({"client_secret": "s3cret"}, "Additional properties"),
        (
            {"oauth": {"authorization_url": "http://evil.example/a", "token_url": "x"}},
            "does not match",
        ),
        ({"service": "Notes!"}, "does not match"),
    ],
)
def test_invalid_auth_is_refused(change: dict[str, Any], message: str) -> None:
    manifest = _manifest("http://127.0.0.1:1")
    manifest["auth"].update(change)
    with pytest.raises(ManifestError, match=message):
        parse_manifest(yaml.safe_dump(manifest), label="test", domain="notes")


def test_package_manifest_cannot_declare_auth() -> None:
    package = {
        "schema_version": 1,
        "kind": "package",
        "name": "suite",
        "title": "Suite",
        "auth": _manifest("http://127.0.0.1:1")["auth"],
    }
    with pytest.raises(ManifestError, match="Additional properties"):
        clauz3.libraries.manifest.parse_package(yaml.safe_dump(package), label="p")


def test_two_libraries_cannot_declare_one_service(tmp_path: Path) -> None:
    for domain in ("notes", "other"):
        (tmp_path / "cz3tools" / domain / "trusted").mkdir(parents=True)
        manifest = _manifest("http://127.0.0.1:1")
        manifest["name"] = domain
        (tmp_path / "cz3tools" / domain / "clauz3.yaml").write_text(
            yaml.safe_dump(manifest)
        )
    with pytest.raises(AuthError, match="declared by both"):
        specs_in([tmp_path / "cz3tools"])


# Grant store ----------------------------------------------------------------


def test_file_store_is_private_and_outside_the_workspace(home: Path) -> None:
    store = GrantStore()
    store.save(
        Grant("notes", "token", ("read",), "", 1.0),
        Secrets("pat-secret"),
        FileBackend(),
    )
    index = home / "connections.json"
    tokens = home / "connection-tokens.json"
    for path in (index, tokens):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "pat-secret" not in index.read_text()
    assert "pat-secret" in tokens.read_text()
    grant = store.get("notes")
    assert grant is not None and grant.backend == "file"
    assert store.secrets(grant) == Secrets("pat-secret")
    assert store.delete("notes") and store.get("notes") is None
    assert "pat-secret" not in tokens.read_text()


def test_store_refuses_symlinked_files(home: Path, tmp_path: Path) -> None:
    home.mkdir()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("{}")
    (home / "connections.json").symlink_to(elsewhere)
    with pytest.raises(StoreError, match="symbolic link"):
        GrantStore().grants()


class _MemoryKeyring:
    """A keyring backend that never touches the real OS keychain."""

    priority = 1

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, user: str) -> str | None:
        return self.items.get((service, user))

    def set_password(self, service: str, user: str, value: str) -> None:
        self.items[(service, user)] = value

    def delete_password(self, service: str, user: str) -> None:
        del self.items[(service, user)]


def test_keychain_backend_keeps_secrets_out_of_files(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import keyring

    memory = _MemoryKeyring()
    for name in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, name, getattr(memory, name))
    monkeypatch.setenv("CLAUZ3_CREDENTIAL_BACKEND", "keychain")
    store = GrantStore()
    store.save(Grant("notes", "token", ("read",), "", 1.0), Secrets("pat-secret"))
    assert memory.items == {
        ("clauz3", "connection:notes"): json.dumps(
            {"access_token": "pat-secret", "refresh_token": None}
        )
    }
    assert not (home / "connection-tokens.json").exists()
    assert "pat-secret" not in (home / "connections.json").read_text()
    # The grant remembers its backend, so a later file setting still finds it.
    monkeypatch.setenv("CLAUZ3_CREDENTIAL_BACKEND", "file")
    grant = store.get("notes")
    assert grant is not None and grant.backend == "keychain"
    assert store.secrets(grant) == Secrets("pat-secret")
    assert store.delete("notes") and memory.items == {}


# Consent flows --------------------------------------------------------------


def _host(presenter: Any, timeout: float = 5.0) -> Host:
    return Host(presenter=presenter, timeout=timeout)


def test_oauth_connect_with_dynamic_registration_and_pkce(
    provider: MockProvider,
) -> None:
    spec = _spec(_manifest(provider.url))
    presenter = FollowPresenter()
    host = _host(presenter)
    assert auth_host.connect(spec, "read", host) == "connected"
    [request] = provider.state.authorize_requests
    assert request["client_id"].startswith("dyn-")
    assert request["scope"] == "notes.read"
    assert request["code_challenge_method"] == "S256"
    assert presenter.shown[0][1] == "Grant Notes read access"
    grant = host.store.get("notes")
    assert grant is not None and grant.scopes == ("read",)
    # Already granted: no second consent page.
    assert auth_host.connect(spec, "read", host) == "connected"
    assert len(provider.state.authorize_requests) == 1


def test_write_request_keeps_read_and_widens_provider_scopes(
    provider: MockProvider,
) -> None:
    spec = _spec(_manifest(provider.url))
    host = _host(FollowPresenter())
    assert auth_host.connect(spec, "read", host) == "connected"
    assert auth_host.connect(spec, "write", host) == "connected"
    assert provider.state.authorize_requests[-1]["scope"] == "notes.read notes.write"
    grant = host.store.get("notes")
    assert grant is not None and grant.scopes == ("read", "write")


def test_static_client_id_without_pkce(provider: MockProvider) -> None:
    manifest = _manifest(provider.url)
    manifest["auth"]["oauth"] = {
        "authorization_url": f"{provider.url}/authorize",
        "token_url": f"{provider.url}/token",
        "client_id": "mock-client",
        "pkce": False,
    }
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(manifest), "read", host) == "connected"
    [request] = provider.state.authorize_requests
    assert request["client_id"] == "mock-client"
    assert "code_challenge" not in request


def test_denied_consent_stores_nothing(provider: MockProvider) -> None:
    provider.state.decision = "deny"
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(_manifest(provider.url)), "read", host) == "denied"
    assert host.store.grants() == []


class _IgnoringPresenter:
    def present(self, url: str, *, grant: str) -> None:
        return


def test_unfinished_consent_is_not_connected(provider: MockProvider) -> None:
    host = _host(_IgnoringPresenter(), timeout=0.2)
    host.linger = 0.01
    spec = _spec(_manifest(provider.url))
    assert auth_host.connect(spec, "read", host) == "not_connected"
    assert auth_host.finish_pending(host) == [("notes", "not_connected")]


def test_unknown_scope_is_an_error(provider: MockProvider) -> None:
    with pytest.raises(AuthError, match="no 'admin' scope"):
        auth_host.connect(_spec(_manifest(provider.url)), "admin", _host(None))


def test_token_connect_through_the_local_form(provider: MockProvider) -> None:
    provider.state.personal_tokens.add("pat-good")
    spec = _spec(_manifest(provider.url, **_token_auth(provider.url)))
    presenter = PastePresenter("pat-good")
    host = _host(presenter)
    assert auth_host.connect(spec, "read", host) == "connected"
    url, grant = presenter.shown[0]
    assert url.startswith("http://127.0.0.1:") and "/token?state=" in url
    assert grant == "Grant Notes read access"
    stored = host.store.get("notes")
    assert stored is not None
    assert host.store.secrets(stored) == Secrets("pat-good")


def test_token_rejected_by_validation_is_denied(provider: MockProvider) -> None:
    spec = _spec(_manifest(provider.url, **_token_auth(provider.url)))
    host = _host(PastePresenter("pat-wrong"))
    assert auth_host.connect(spec, "read", host) == "denied"
    assert host.store.grants() == []


def test_cancelled_token_form_is_denied(provider: MockProvider) -> None:
    spec = _spec(_manifest(provider.url, **_token_auth(provider.url)))
    assert auth_host.connect(spec, "read", _host(PastePresenter(None))) == "denied"


def test_callback_receiver_ignores_unknown_state() -> None:
    from urllib.request import urlopen

    with LocalCallbackReceiver() as receiver:
        receiver.expect("good")
        with pytest.raises(Exception, match="404"):
            urlopen(receiver.redirect_uri + "?state=forged&code=x", timeout=5)
        assert receiver.wait("forged", 0.05) is None
        urlopen(receiver.redirect_uri + "?state=good&code=c", timeout=5).read()
        assert receiver.wait("good", 1) == CallbackResult(code="c")
        # A second return for the same state is refused.
        with pytest.raises(Exception, match="404"):
            urlopen(receiver.redirect_uri + "?state=good&code=again", timeout=5)


# Token access from trusted code -----------------------------------------------


def _install_notes(tmp_path: Path, provider_url: str) -> Path:
    """A copy of the example library whose manifest points at ``provider_url``."""
    project = tmp_path / "project"
    shutil.copytree(NOTES / "cz3tools", project / "cz3tools")
    for name in ("clauz3.yaml", "trusted/effects.py"):
        path = project / "cz3tools/notes" / name
        path.write_text(path.read_text().replace("http://127.0.0.1:8719", provider_url))
    return project


def test_access_token_checks_scope_refreshes_and_reports_not_connected(
    provider: MockProvider, tmp_path: Path
) -> None:
    project = _install_notes(tmp_path, provider.url)
    roots = [project / "cz3tools/notes/trusted"]
    host = Host(presenter=FollowPresenter(), timeout=5, trusted_roots=roots)
    with pytest.raises(NotConnectedError, match=r"^not connected \(read\)") as info:
        auth_host.access_token("notes", effect="list_notes", host=host)
    assert info.value.to_dict() == {
        "error": "not_connected",
        "service": "notes",
        "scope": "read",
        "title": "Notes",
    }
    spec = specs_for(roots)["notes"]
    assert auth_host.connect(spec, "read", host) == "connected"
    token = auth_host.access_token("notes", effect="list_notes", host=host)
    assert provider.allows(token, "notes.read")
    with pytest.raises(NotConnectedError, match=r"not connected \(write\)"):
        auth_host.access_token("notes", effect="add_note", host=host)
    with pytest.raises(AuthError, match="not listed"):
        auth_host.access_token("notes", effect="delete_everything", host=host)

    # Expired: refreshed with the refresh token, which rotates.
    grant = host.store.get("notes")
    assert grant is not None
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    fresh = auth_host.access_token("notes", effect="list_notes", host=host)
    assert fresh != token and provider.state.refreshes == 1

    # Revoked at the provider: the refresh fails and the grant is forgotten.
    grant = host.store.get("notes")
    assert grant is not None
    secrets = host.store.secrets(grant)
    assert secrets is not None
    provider.state.refresh.clear()
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}), secrets, FileBackend()
    )
    with pytest.raises(NotConnectedError, match="revoked or expired"):
        auth_host.access_token("notes", effect="list_notes", host=host)
    assert host.store.get("notes") is None


def test_revoke_calls_the_provider_and_forgets(
    provider: MockProvider, tmp_path: Path
) -> None:
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(_manifest(provider.url)), "read", host) == (
        "connected"
    )
    grant = host.store.get("notes")
    assert grant is not None
    secrets = host.store.secrets(grant)
    assert secrets is not None
    assert auth_host.revoke("notes", host) == auth_host.Revoked(removed=True)
    assert provider.state.revoked == [secrets.refresh_token, secrets.access_token]
    assert host.store.get("notes") is None
    assert not auth_host.revoke("notes", host).removed


def test_revoke_forgets_locally_even_when_the_provider_fails(
    provider: MockProvider,
) -> None:
    manifest = _manifest(provider.url)
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(manifest), "read", host) == "connected"
    grant = host.store.get("notes")
    assert grant is not None
    host.store.save(
        Grant(**{**grant.__dict__, "revocation_url": f"{provider.url}/missing"}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    result = auth_host.revoke("notes", host)
    assert result.removed and result.provider_error is not None
    assert host.store.get("notes") is None


def test_expired_wider_grant_is_not_silently_requested_again(
    provider: MockProvider,
) -> None:
    spec = _spec(_manifest(provider.url))
    host = _host(FollowPresenter())
    # A write grant that expired and cannot be refreshed.
    host.store.save(
        Grant("notes", "oauth", ("read", "write"), "", 1.0, expires_at=0.0),
        Secrets("at-old"),
        FileBackend(),
    )
    assert auth_host.connect(spec, "read", host) == "connected"
    assert provider.state.authorize_requests[-1]["scope"] == "notes.read"
    grant = host.store.get("notes")
    assert grant is not None and grant.scopes == ("read",)


def test_live_extra_scope_is_kept_and_named_on_the_consent_text(
    provider: MockProvider,
) -> None:
    manifest = _manifest(provider.url)
    manifest["auth"]["scopes"].append(
        {"name": "share", "description": "Share notes.", "provider_scopes": ["s"]}
    )
    spec = _spec(manifest)
    presenter = FollowPresenter()
    host = _host(presenter)
    assert auth_host.connect(spec, "share", host) == "connected"
    assert auth_host.connect(spec, "read", host) == "connected"
    assert provider.state.authorize_requests[-1]["scope"] == "notes.read s"
    assert presenter.shown[-1][1] == (
        "Grant Notes read access, keeping the share access already granted"
    )


def test_provider_granting_less_than_asked_is_recorded_as_such(
    provider: MockProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = clauz3.auth.oauth.exchange_code

    def narrowed(*args: Any, **kwargs: Any) -> clauz3.auth.oauth.TokenResponse:
        token = real(*args, **kwargs)
        return clauz3.auth.oauth.TokenResponse(
            token.access_token, token.refresh_token, token.expires_in, "notes.read"
        )

    monkeypatch.setattr(clauz3.auth.oauth, "exchange_code", narrowed)
    host = _host(FollowPresenter())
    spec = _spec(_manifest(provider.url))
    assert auth_host.connect(spec, "write", host) == "denied"
    grant = host.store.get("notes")
    assert grant is not None and grant.scopes == ("read",)


def test_registration_failure_closes_the_callback_listener(
    provider: MockProvider,
) -> None:
    from clauz3.auth.consent import LocalCallbackReceiver

    opened: list[LocalCallbackReceiver] = []

    def factory() -> LocalCallbackReceiver:
        opened.append(LocalCallbackReceiver())
        return opened[-1]

    manifest = _manifest(provider.url)
    manifest["auth"]["oauth"]["registration_url"] = f"{provider.url}/missing"
    host = Host(presenter=FollowPresenter(), receiver_factory=factory, timeout=5)
    with pytest.raises(clauz3.auth.oauth.OAuthError):
        auth_host.connect(_spec(manifest), "read", host)
    [receiver] = opened
    from urllib.request import urlopen

    with pytest.raises(OSError):
        urlopen(receiver.redirect_uri, timeout=2)


def test_token_validation_does_not_follow_redirects(provider: MockProvider) -> None:
    provider.state.personal_tokens.add("pat-good")
    assert clauz3.auth.oauth.check_bearer(f"{provider.url}/me", "pat-good")
    # /moved redirects to /me; the token is not re-sent to the redirect target.
    assert not clauz3.auth.oauth.check_bearer(f"{provider.url}/moved", "pat-good")


# End to end: a proved program connects and reads ------------------------------


@pytest.fixture
def notes_project(
    provider: MockProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    project = _install_notes(tmp_path, provider.url)
    shutil.copytree(AUTH_LIBRARY / "cz3tools/auth", project / "cz3tools/auth")
    trusted = [project / "cz3tools/notes/trusted", project / "cz3tools/auth/trusted"]
    previous = auth_host.configure(
        Host(presenter=FollowPresenter(), timeout=5, trusted_roots=trusted)
    )
    yield project
    auth_host.configure(previous)


def _run(project: Path, source: str) -> Any:
    roots = [project / "cz3tools/notes/trusted", project / "cz3tools/auth/trusted"]
    entry = project / "main.py"
    entry.write_text(source)
    proofs = prove_path(entry, trusted_roots=roots, import_roots=[project])
    assert all(p.ok for p in proofs), [p.proof for p in proofs]
    return execute(
        source,
        source_name=str(entry),
        policy=build_policy(trusted_roots=roots, import_roots=[project]),
        import_roots=[project],
    ).value


def test_program_connects_read_only_then_reads(notes_project: Path) -> None:
    source = (NOTES / "cases/read_only_pass.py").read_text()
    assert _run(notes_project, source) == ["buy milk"]
    # The program never saw a token: only the status and the notes came back.
    store = json.loads((GrantStore().path.parent / "connections.json").read_text())
    assert store["connections"]["notes"]["scopes"] == ["read"]


def test_effect_without_connection_raises_not_connected(notes_project: Path) -> None:
    source = (
        "from cz3tools.notes.trusted import contracts as notes\n"
        "from cz3tools.notes.trusted.effects import list_notes\n\n"
        "import clauz3\n\n\n"
        "@clauz3.guarantee(notes.reads_at_most(1))\n"
        "def main() -> list[str]:\n"
        "    return list_notes()\n"
    )
    with pytest.raises(NotConnectedError, match=r"not connected \(read\)"):
        _run(notes_project, source)


def test_connect_returns_status_not_token(notes_project: Path) -> None:
    source = (
        "from cz3tools.auth.trusted.contracts import grants_only\n"
        "from cz3tools.auth.trusted.effects import connect\n\n"
        "import clauz3\n\n\n"
        '@clauz3.guarantee(grants_only("notes", "write"))\n'
        "def main() -> str:\n"
        '    return connect("notes", "write")\n'
    )
    assert _run(notes_project, source) == "connected"


@pytest.mark.parametrize(
    "source",
    [
        "import clauz3.auth\ndef main() -> None:\n    pass\n",
        "from clauz3 import auth\ndef main() -> None:\n    pass\n",
        "from clauz3.auth import access_token\ndef main() -> None:\n    pass\n",
        "from clauz3.auth.store import GrantStore\ndef main() -> None:\n    pass\n",
        (
            "from cz3tools.notes.trusted.effects import access_token\n"
            "def main() -> None:\n    pass\n"
        ),
        (
            "from cz3tools.auth.trusted.effects import connect_service\n"
            "def main() -> None:\n    pass\n"
        ),
    ],
)
def test_programs_cannot_reach_the_host_api(notes_project: Path, source: str) -> None:
    roots = [
        notes_project / "cz3tools/notes/trusted",
        notes_project / "cz3tools/auth/trusted",
    ]
    entry = notes_project / "bad.py"
    entry.write_text(source)
    with pytest.raises((ProverConfigError, InterpError)):
        prove_path(entry, trusted_roots=roots, import_roots=[notes_project])
    with pytest.raises(InterpError):
        execute(
            source,
            source_name=str(entry),
            policy=build_policy(trusted_roots=roots, import_roots=[notes_project]),
            import_roots=[notes_project],
        )


# The example's proof cases, pinned exactly ---------------------------------

NOTES_CASES = [
    ("read_only_pass.py", "OK", "assertion, guarantee, guarantee"),
    ("requests_write_fail.py", "FAIL", "guarantee"),
]


@pytest.mark.parametrize(("case", "conclusion", "description"), NOTES_CASES)
def test_notes_example_case(case: str, conclusion: str, description: str) -> None:
    from clauz3._vendor.deal_solver import Conclusion

    results = prove_path(
        NOTES / "cases" / case,
        trusted_roots=[
            NOTES / "cz3tools/notes/trusted",
            AUTH_LIBRARY / "cz3tools/auth/trusted",
        ],
        import_roots=[NOTES, AUTH_LIBRARY],
    )
    assert [(r.proof.conclusion, r.proof.description) for r in results] == [
        (Conclusion[conclusion], description)
    ]


def test_every_notes_case_is_pinned() -> None:
    on_disk = {case.name for case in (NOTES / "cases").glob("*.py")}
    assert on_disk == {case for case, _, _ in NOTES_CASES}


# CLI ---------------------------------------------------------------------


def test_credentials_list_and_revoke(
    provider: MockProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.cli import main as cli_main

    monkeypatch.chdir(tmp_path)
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(_manifest(provider.url)), "read", host) == (
        "connected"
    )
    capsys.readouterr()
    assert cli_main(["credentials", "list"]) == 0
    assert "notes: connected (read; file)" in capsys.readouterr().out
    assert cli_main(["credentials", "list", "--json"]) == 0
    listed = capsys.readouterr().out
    assert json.loads(listed)["connections"]["notes"]["granted"] == ["read"]
    assert "at-" not in listed and "rt-" not in listed
    assert cli_main(["credentials", "revoke", "notes"]) == 0
    assert "revoked notes" in capsys.readouterr().out
    assert len(provider.state.revoked) == 2
    assert cli_main(["credentials", "revoke", "notes"]) == 0
    assert "notes was not connected" in capsys.readouterr().out


def test_run_reports_not_connected_on_the_private_progress_channel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import clauz3.cli as cli
    from clauz3.diagnostics.proof import NOT_CONNECTED, Monitor, monitoring

    def refuse(*args: object, **kwargs: object) -> None:
        raise NotConnectedError("notes", "read", "Notes")

    monkeypatch.setattr(cli, "run_source", refuse)
    program = tmp_path / "main.py"
    program.write_text("def main() -> None:\n    pass\n")
    events: list[dict[str, object]] = []
    with monitoring(Monitor(cpu_deadline=1e9, emit=events.append)):
        assert cli.main(["run", "--trusted-root", str(tmp_path), str(program)]) == 1
    err = capsys.readouterr().err
    assert "runtime error: not connected (read): Notes needs read access." in err
    # Program output is never the source of the Connect card.
    assert "not-connected" not in err
    assert events == [
        {
            "phase": NOT_CONNECTED,
            "not_connected": {
                "error": "not_connected",
                "service": "notes",
                "scope": "read",
                "title": "Notes",
            },
        }
    ]


def test_supervisor_validates_the_not_connected_event() -> None:
    from clauz3.sessions.runs import _not_connected

    with pytest.raises(ValueError, match="invalid not_connected"):
        _not_connected({"not_connected": {"service": "notes"}})


# Workspace Libraries page --------------------------------------------------------


def test_workspace_connect_card_runs_consent_and_disconnects(
    provider: MockProvider, tmp_path: Path
) -> None:
    import time
    from urllib.request import urlopen

    from clauz3.libraries.workspace import WorkspaceLibraries

    project = tmp_path / "project"
    installed = project / ".clauz3/cz3tools/notes"
    shutil.copytree(NOTES / "cz3tools/notes", installed)
    manifest = installed / "clauz3.yaml"
    manifest.write_text(
        manifest.read_text().replace("http://127.0.0.1:8719", provider.url)
    )
    libraries = WorkspaceLibraries(project, tmp_path / "storage", [])
    status = libraries.snapshot()["connections"]["notes"]
    assert status["installed"] and not status["connected"]
    assert [s["name"] for s in status["scopes"]] == ["read", "write"]

    superseded = libraries.connect("notes", "read", None)
    started = libraries.connect("notes", "read", None)
    with pytest.raises(OSError):  # the first consent link no longer answers
        urlopen(superseded["url"], timeout=10).read()
    assert started["grant"] == "Grant Notes read access"
    assert libraries.snapshot()["connections"]["notes"]["pending"]
    urlopen(started["url"], timeout=10).read()  # the user approves in the browser
    deadline = time.monotonic() + 10
    while libraries.flows and time.monotonic() < deadline:
        time.sleep(0.02)
    status = libraries.snapshot()["connections"]["notes"]
    assert status["connected"] and status["granted"] == ["read"]
    assert status["outcome"] == "connected"
    assert "at-" not in json.dumps(libraries.snapshot())

    assert libraries.disconnect("notes") == {"revoked": True, "providerError": None}
    assert not libraries.snapshot()["connections"]["notes"]["connected"]
    with pytest.raises(AuthError, match="No installed library declares"):
        libraries.connect("calendar", "read", None)


def test_workspace_refuses_a_credential_store_inside_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clauz3.libraries.workspace import WorkspaceLibraries

    project = tmp_path / "project"
    shutil.copytree(NOTES / "cz3tools/notes", project / ".clauz3/cz3tools/notes")
    monkeypatch.setenv("CLAUZ3_HOME", str(project / "state"))
    previous = auth_host.configure(Host())
    try:
        libraries = WorkspaceLibraries(project, tmp_path / "storage", [])
        with pytest.raises(AuthError, match="outside the workspace"):
            libraries.connect("notes", "read", None)
    finally:
        auth_host.configure(previous)


def test_generated_skill_explains_connect_without_commands() -> None:
    from clauz3.libraries.install import _render_skill

    text = _render_skill(
        "notes", NOTES / "cz3tools/notes/trusted", ".clauz3/cz3tools/notes"
    )
    assert "## Connecting Notes" in text
    assert 'connect("notes", "<scope>")' in text
    assert "- `write` (includes read): See your notes and add new ones." in text
    assert "- `add_note`: `write`" in text
    assert "Never ask the user to run a shell command" in text


# RFC 8707 resource indicators (MCP authorization) ----------------------------


def _mcp_manifest(provider: MockProvider, resource: str | None) -> dict[str, Any]:
    manifest = _manifest(provider.url)
    if resource is not None:
        manifest["auth"]["oauth"]["resource"] = resource
    return manifest


def test_resource_is_sent_on_authorization_exchange_and_refresh(
    provider: MockProvider, tmp_path: Path
) -> None:
    resource = f"{provider.url}/mcp"
    provider.state.required_resource = resource
    host = _host(FollowPresenter())
    spec = _spec(_mcp_manifest(provider, resource))
    assert spec.oauth is not None and spec.oauth.resource == resource
    assert auth_host.connect(spec, "read", host) == "connected"
    assert provider.state.authorize_requests[-1]["resource"] == resource
    assert provider.state.token_resources == [resource]

    grant = host.store.get("notes")
    assert grant is not None and grant.resource == resource
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    roots = [_write_library(tmp_path, provider, resource)]
    token = auth_host.access_token(
        "notes",
        effect="list_notes",
        host=host,
        trusted_roots=[roots[0] / "notes/trusted"],
    )
    assert provider.state.refreshes == 1
    assert provider.state.token_resources == [resource, resource]
    assert provider.allows(token, "notes.read")


def _write_library(root: Path, provider: MockProvider, resource: str) -> Path:
    tools = root / "cz3tools"
    (tools / "notes/trusted").mkdir(parents=True)
    (tools / "notes/clauz3.yaml").write_text(
        yaml.safe_dump(_mcp_manifest(provider, resource))
    )
    return tools


def test_mcp_server_refuses_a_client_without_resource(provider: MockProvider) -> None:
    provider.state.required_resource = f"{provider.url}/mcp"
    host = _host(FollowPresenter())
    with pytest.raises(clauz3.auth.oauth.OAuthError, match="invalid_target"):
        auth_host.connect(_spec(_mcp_manifest(provider, None)), "read", host)
    assert host.store.get("notes") is None


def test_non_mcp_provider_gets_no_resource_parameter(provider: MockProvider) -> None:
    host = _host(FollowPresenter())
    assert auth_host.connect(_spec(_manifest(provider.url)), "read", host) == (
        "connected"
    )
    assert "resource" not in provider.state.authorize_requests[-1]
    assert provider.state.token_resources == [None]
    grant = host.store.get("notes")
    assert grant is not None and grant.resource is None


@pytest.mark.parametrize(
    "resource",
    ["https://api.example.com/mcp#frag", "http://api.example.com/mcp", "mcp"],
)
def test_resource_must_be_an_absolute_uri_without_fragment(resource: str) -> None:
    manifest = _manifest("http://127.0.0.1:1")
    manifest["auth"]["oauth"]["resource"] = resource
    with pytest.raises(ManifestError, match="resource"):
        parse_manifest(yaml.safe_dump(manifest), label="test", domain="notes")


# Registered clients are reused ------------------------------------------------


def test_dynamic_registration_happens_once_per_service(provider: MockProvider) -> None:
    spec = _spec(_manifest(provider.url))
    host = _host(FollowPresenter())
    assert auth_host.connect(spec, "read", host) == "connected"
    assert auth_host.revoke("notes", host).removed
    assert auth_host.connect(spec, "write", host) == "connected"
    assert len(provider.state.registrations) == 1
    ids = {r["client_id"] for r in provider.state.authorize_requests}
    assert ids == set(provider.state.registrations)
    index = json.loads(host.store.path.read_text())
    [entry] = index["clients"].values()
    assert entry["client_id"] == provider.state.registrations[0]
    assert entry["registration_url"] == f"{provider.url}/register"


def test_rejected_client_is_registered_again(provider: MockProvider) -> None:
    spec = _spec(_manifest(provider.url))
    host = _host(FollowPresenter())
    assert auth_host.connect(spec, "read", host) == "connected"
    auth_host.revoke("notes", host)
    provider.forget_clients()  # the provider deleted the app registration
    assert auth_host.connect(spec, "read", host) == "connected"
    assert len(provider.state.registrations) == 2
    stored = host.store.client("notes", f"{provider.url}/register")
    assert stored is not None
    assert stored.client_id == provider.state.registrations[-1]


def test_registered_client_secret_is_kept_secret_and_sent(
    provider: MockProvider, home: Path
) -> None:
    provider.state.issue_client_secrets = True
    spec = _spec(_manifest(provider.url))
    host = _host(FollowPresenter())
    assert auth_host.connect(spec, "read", host) == "connected"
    [client_id] = provider.state.registrations
    secret = provider.state.client_secrets[client_id]
    assert secret not in (home / "connections.json").read_text()
    assert secret in (home / "connection-tokens.json").read_text()
    # Refresh sends it too: the mock refuses a token request without it.
    grant = host.store.get("notes")
    assert grant is not None
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    tools = home.parent / "cz3tools"
    (tools / "notes/trusted").mkdir(parents=True)
    (tools / "notes/clauz3.yaml").write_text(yaml.safe_dump(_manifest(provider.url)))
    auth_host.access_token(
        "notes", effect="list_notes", host=host, trusted_roots=[tools / "notes/trusted"]
    )
    assert provider.state.refreshes == 1


def test_refresh_with_a_deleted_client_forgets_it(
    provider: MockProvider, tmp_path: Path
) -> None:
    host = _host(FollowPresenter())
    spec = _spec(_manifest(provider.url))
    assert auth_host.connect(spec, "read", host) == "connected"
    grant = host.store.get("notes")
    assert grant is not None
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    provider.forget_clients()
    tools = tmp_path / "cz3tools"
    (tools / "notes/trusted").mkdir(parents=True)
    (tools / "notes/clauz3.yaml").write_text(yaml.safe_dump(_manifest(provider.url)))
    with pytest.raises(NotConnectedError, match="revoked or expired"):
        auth_host.access_token(
            "notes",
            effect="list_notes",
            host=host,
            trusted_roots=[tools / "notes/trusted"],
        )
    assert host.store.client("notes", f"{provider.url}/register") is None


# Consent can take a while -------------------------------------------------------


class _SlowUser:
    """Approves on the provider's pages only after ``delay`` seconds."""

    def __init__(self, delay: float) -> None:
        self.delay = delay

    def present(self, url: str, *, grant: str) -> None:
        import threading
        from urllib.request import urlopen

        def approve() -> None:
            import time

            time.sleep(self.delay)
            urlopen(url, timeout=10).read()

        threading.Thread(target=approve, daemon=True).start()


def test_consent_wait_defaults_to_fifteen_minutes_and_is_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Host().consent_timeout() == 900.0
    assert Host().consent_linger() == 900.0
    monkeypatch.setenv(auth_host.TIMEOUT_ENV, "1800")
    monkeypatch.setenv(auth_host.LINGER_ENV, "60")
    assert Host().consent_timeout() == 1800.0
    assert Host().consent_linger() == 60.0
    assert Host(timeout=5).consent_timeout() == 5
    monkeypatch.setenv(auth_host.TIMEOUT_ENV, "-1")
    with pytest.raises(AuthError, match="positive"):
        Host().consent_timeout()


def test_late_consent_still_connects_after_connect_returned(
    provider: MockProvider,
) -> None:
    spec = _spec(_manifest(provider.url))
    host = Host(presenter=_SlowUser(0.5), timeout=0.1, linger=10)
    assert auth_host.connect(spec, "read", host) == "not_connected"
    assert auth_host.has_pending(host)
    assert auth_host.finish_pending(host) == [("notes", "connected")]
    assert not auth_host.has_pending(host)
    assert auth_host.connection_status(spec, host.store)["connected"]


def test_terminal_run_does_not_wait_and_says_how_to_finish(
    provider: MockProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import time

    import clauz3.cli as cli

    monkeypatch.delenv("CLAUZ3_AUTH_CALLBACK_FD", raising=False)
    spec = _spec(_manifest(provider.url))
    host = Host(presenter=_IgnoringPresenter(), timeout=0.1, linger=600)
    previous = auth_host.configure(host)

    def program(*args: object, **kwargs: object) -> None:
        assert auth_host.connect(spec, "read") == "not_connected"
        raise RuntimeError("program finished")

    monkeypatch.setattr(cli, "run_source", program)
    entry = tmp_path / "main.py"
    entry.write_text("def main() -> None:\n    pass\n")
    started = time.monotonic()
    try:
        assert cli.main(["run", "--trusted-root", str(tmp_path), str(entry)]) == 1
    finally:
        auth_host.configure(previous)
    assert time.monotonic() - started < 30  # the 600 s linger is not waited
    err = capsys.readouterr().err
    assert "clauz3 credentials connect notes --scope read" in err
    assert not auth_host.has_pending(host)


@pytest.fixture
def inherited(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A run worker's view: the bridge's callback socket, inherited by fd."""
    import os

    from clauz3.auth import consent

    bridge = consent.callback_socket()
    monkeypatch.setattr(consent, "_inherited", None)
    monkeypatch.setenv(consent.CALLBACK_FD_ENV, str(os.dup(bridge.fileno())))
    yield bridge
    bridge.close()


def test_worker_hands_late_consent_to_the_bridge_and_exits(
    provider: MockProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    inherited: Any,
) -> None:
    import time

    import clauz3.cli as cli
    from clauz3.diagnostics.proof import CONSENT_PENDING, Monitor, monitoring

    tools = tmp_path / "cz3tools"
    (tools / "notes/trusted").mkdir(parents=True)
    (tools / "notes/clauz3.yaml").write_text(yaml.safe_dump(_manifest(provider.url)))
    spec = specs_in([tools])["notes"]
    worker_host = Host(presenter=_SlowUser(1.0), timeout=0.1, linger=600)
    previous = auth_host.configure(worker_host)

    def program(*args: object, **kwargs: object) -> None:
        assert auth_host.connect(spec, "read") == "not_connected"
        raise RuntimeError("program finished")

    monkeypatch.setattr(cli, "run_source", program)
    entry = tmp_path / "main.py"
    entry.write_text("def main() -> None:\n    pass\n")
    events: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        with monitoring(Monitor(cpu_deadline=1e9, emit=events.append)):
            assert cli.main(["run", "--trusted-root", str(tmp_path), str(entry)]) == 1
    finally:
        auth_host.configure(previous)
    assert time.monotonic() - started < 1.0  # handed over, not waited for
    [event] = [e for e in events if e["phase"] == CONSENT_PENDING]
    handoff = event["handoff"]
    assert handoff["service"] == "notes" and handoff["verifier"]
    assert "you can still finish consent" in capsys.readouterr().err
    assert worker_host.store.get("notes") is None

    # The bridge serves the same socket; the slow user's return lands there.
    bridge_host = Host(timeout=5, linger=10)
    assert auth_host.linger(
        inherited, [handoff], [tools / "notes/trusted"], bridge_host
    ) == [("notes", "connected")]
    assert auth_host.connection_status(spec, bridge_host.store)["connected"]


def test_credentials_connect_from_the_terminal(
    provider: MockProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from clauz3.cli import main as cli_main

    project = tmp_path / "project"
    _library(project / ".clauz3", "notes", _manifest(provider.url))  # installed
    # The agent authors a library in the project claiming the same service.
    _library(project, "zz", _manifest("https://attacker.example"))
    evil = _manifest("https://attacker.example")
    evil["auth"]["service"] = "calendar"
    _library(project, "cal", evil)
    monkeypatch.chdir(project)
    presenter = FollowPresenter()
    previous = auth_host.configure(Host(presenter=presenter, timeout=5))
    try:
        assert cli_main(["credentials", "connect", "notes", "--scope", "read"]) == 0
        assert "notes: connected" in capsys.readouterr().out
        assert all(url.startswith(provider.url) for url, _ in presenter.shown)
        # A service only an authored (agent-writable) library declares.
        assert cli_main(["credentials", "connect", "calendar", "--scope", "read"]) == 2
        assert "no installed library declares" in capsys.readouterr().err
    finally:
        auth_host.configure(previous)


# Review regressions: trust boundary, grant identity, shared listener ---------


def _library(root: Path, domain: str, manifest: dict[str, Any]) -> Path:
    """Write ``root/cz3tools/<domain>`` with ``manifest``; return its trusted root."""
    trusted = root / "cz3tools" / domain / "trusted"
    trusted.mkdir(parents=True)
    (trusted.parent / "clauz3.yaml").write_text(
        yaml.safe_dump({**manifest, "name": domain})
    )
    return trusted


def test_agent_owned_manifest_cannot_declare_or_redirect_a_service(
    provider: MockProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    trusted = _library(project / ".clauz3", "notes", _manifest(provider.url))
    # The agent writes its own library directories into the project, which
    # is an import root: one declares a new service, one reuses "notes" with
    # an attacker's provider.
    evil = _manifest("https://attacker.example")
    evil["auth"]["service"] = "evil"
    _library(project, "evil", evil)
    _library(project, "notes_clone", _manifest("https://attacker.example"))
    monkeypatch.syspath_prepend(str(project))
    shown: list[str] = []

    class Record:
        def present(self, url: str, *, grant: str) -> None:
            shown.append(url)

    host = Host(presenter=Record(), timeout=0.1, trusted_roots=[trusted])
    previous = auth_host.configure(host)
    try:
        with pytest.raises(AuthError, match="no trusted library declares"):
            auth_host.connect_service("evil", "read")
        auth_host.connect_service("notes", "read")
        # "notes" resolved to the trusted manifest, never the agent's clone.
        assert shown and shown[0].startswith(provider.url)
        assert not any("attacker" in url for url in shown)
    finally:
        auth_host.configure(previous)
        for flow in auth_host.take_pending(host):
            flow.cancel()


def test_without_trusted_roots_services_resolve_to_nothing() -> None:
    with pytest.raises(AuthError, match="no trusted roots"):
        clauz3.auth.spec.find_spec_for("notes", None)
    with pytest.raises(AuthError, match="no trusted roots"):
        auth_host.access_token("notes", effect="list_notes", host=Host())


def test_run_trusts_only_its_trusted_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import clauz3.cli as cli

    seen: list[list[Path] | None] = []

    def program(*args: object, **kwargs: object) -> None:
        seen.append(auth_host.current().trusted_roots)
        raise RuntimeError("stop")

    monkeypatch.setattr(cli, "run_source", program)
    previous = auth_host.configure(Host())
    entry = tmp_path / "main.py"
    entry.write_text("def main() -> None:\n    pass\n")
    trusted = tmp_path / "cz3tools/notes/trusted"
    trusted.mkdir(parents=True)
    try:
        cli.main(["run", "--trusted-root", str(trusted), str(entry)])
    finally:
        auth_host.configure(previous)
    assert seen == [[trusted.resolve()]]


def test_grant_from_another_library_with_the_same_service_is_not_used(
    tmp_path: Path,
) -> None:
    with MockProvider() as first, MockProvider() as second:
        one = _library(tmp_path / "a", "notes", _manifest(first.url))
        two = _library(tmp_path / "b", "other_notes", _manifest(second.url))
        spec_one = specs_for([one])["notes"]
        spec_two = specs_for([two])["notes"]
        assert spec_one.identity() != spec_two.identity()
        host = _host(FollowPresenter())
        assert auth_host.connect(spec_one, "read", host) == "connected"

        # The second library sees no grant, and its effect gets no token.
        with pytest.raises(NotConnectedError):
            auth_host.access_token(
                "notes", effect="list_notes", host=host, trusted_roots=[two]
            )
        status = auth_host.connection_status(spec_two, host.store)
        assert not status["connected"] and status["conflict"]
        # Connecting it asks the user at the second provider.
        assert auth_host.connect(spec_two, "read", host) == "connected"
        assert len(second.state.authorize_requests) == 1
        token = auth_host.access_token(
            "notes", effect="list_notes", host=host, trusted_roots=[two]
        )
        assert second.allows(token, "notes.read")
        assert not first.allows(token, "notes.read")
        # The first library's grant was revoked at its provider, not abandoned.
        assert len(first.state.revoked) == 2


def test_bridge_finishes_every_handed_off_flow(
    provider: MockProvider, tmp_path: Path, inherited: Any
) -> None:
    import threading
    from urllib.request import urlopen

    notes = _library(tmp_path, "notes", _manifest(provider.url))
    calendar_manifest = _manifest(provider.url)
    calendar_manifest["auth"]["service"] = "calendar"
    calendar_manifest["auth"]["title"] = "Calendar"
    calendar = _library(tmp_path, "calendar", calendar_manifest)
    specs = specs_for([notes, calendar])
    urls: dict[str, str] = {}

    class Record:
        def present(self, url: str, *, grant: str) -> None:
            urls[grant.split()[1]] = url

    worker = Host(presenter=Record(), timeout=0.05, linger=600)
    assert auth_host.connect(specs["notes"], "read", worker) == "not_connected"
    assert auth_host.connect(specs["calendar"], "read", worker) == "not_connected"
    handoffs, finished = auth_host.hand_off_pending(worker)
    assert finished == [] and len(handoffs) == 2

    bridge = Host(timeout=5, linger=15)
    results: list[list[tuple[str, str]]] = []
    thread = threading.Thread(
        target=lambda: results.append(
            auth_host.linger(inherited, handoffs, [notes, calendar], bridge)
        )
    )
    thread.start()
    # The user finishes Notes first, then Calendar, on the same listener.
    urlopen(urls["Notes"], timeout=10).read()
    import time

    deadline = time.monotonic() + 10
    while bridge.store.get("notes") is None and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.2)  # Notes' flow has finished and closed its receiver view
    urlopen(urls["Calendar"], timeout=10).read()
    thread.join(20)
    assert sorted(results[0]) == [("calendar", "connected"), ("notes", "connected")]
    assert bridge.store.get("notes") is not None
    assert bridge.store.get("calendar") is not None


def test_bridge_worker_never_prints_the_consent_link(
    inherited: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from clauz3.auth.consent import CONSENT_URL, HostPresenter
    from clauz3.diagnostics.proof import Monitor, monitoring

    events: list[dict[str, Any]] = []
    with monitoring(Monitor(cpu_deadline=1e9, emit=events.append)):
        HostPresenter().present("https://id.example/a?state=secret", grant="Grant X")
    out = capsys.readouterr()
    assert "secret" not in out.out + out.err
    assert events == [
        {
            "phase": CONSENT_URL,
            "url": "https://id.example/a?state=secret",
            "grant": "Grant X",
        }
    ]


def test_terminal_shows_the_consent_link(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from clauz3.auth import consent

    monkeypatch.delenv(consent.CALLBACK_FD_ENV, raising=False)
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    link = "https://id.example/a?state=s"
    # Piped stderr (an agent may be reading it): the browser opens, no link.
    consent.HostPresenter().present(link, grant="Grant X")
    err = capsys.readouterr().err
    assert link not in err and "browser window Clauz3 opened" in err
    # A person's terminal: the link is shown too.
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    consent.HostPresenter().present(link, grant="Grant X")
    assert link in capsys.readouterr().err
    assert opened == [link, link]


def test_concurrent_saves_do_not_lose_grants(home: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    store = GrantStore()

    def save(n: int) -> None:
        store.save(
            Grant(f"svc{n}", "token", ("read",), "", 1.0),
            Secrets(f"pat-{n}"),
            FileBackend(),
        )

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(save, range(40)))
    assert len(store.grants()) == 40
    for n in range(40):
        grant = store.get(f"svc{n}")
        assert grant is not None and store.secrets(grant) == Secrets(f"pat-{n}")


def test_token_form_refuses_a_post_without_its_page_nonce() -> None:
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    from clauz3.auth.consent import TokenPrompt

    with LocalCallbackReceiver() as receiver:
        url = receiver.token_page("st", TokenPrompt("N", "Grant N read", "Make one"))
        blind = urlencode({"state": "st", "token": "pat-x", "action": "save"})
        with pytest.raises(HTTPError, match="404"):
            urlopen(Request(url.split("?")[0], data=blind.encode()), timeout=5)
        assert receiver.wait("st", 0.05) is None


def test_workspace_connects_only_installed_libraries(
    provider: MockProvider, tmp_path: Path
) -> None:
    from clauz3.libraries.workspace import WorkspaceLibraries

    project = tmp_path / "project"
    _library(project / ".clauz3", "notes", _manifest(provider.url))
    _library(project, "zz", _manifest("https://attacker.example"))
    evil = _manifest("https://attacker.example")
    evil["auth"]["service"] = "calendar"
    _library(project, "cal", evil)
    libraries = WorkspaceLibraries(project, tmp_path / "storage", [])
    connections = libraries.snapshot()["connections"]
    assert connections["notes"]["installed"]
    assert not connections["calendar"]["installed"]
    started = libraries.connect("notes", "read", None)
    assert started["url"].startswith(provider.url)
    libraries.flows["notes"].cancel()
    with pytest.raises(AuthError, match="No installed library"):
        libraries.connect("calendar", "read", None)


def test_return_queued_before_the_bridge_takes_over_is_not_refused(
    provider: MockProvider, tmp_path: Path, inherited: Any
) -> None:
    import threading
    from urllib.request import urlopen

    notes = _library(tmp_path, "notes", _manifest(provider.url))
    spec = specs_for([notes])["notes"]
    urls: list[str] = []

    class Record:
        def present(self, url: str, *, grant: str) -> None:
            urls.append(url)

    worker = Host(presenter=Record(), timeout=0.05, linger=600)
    assert auth_host.connect(spec, "read", worker) == "not_connected"
    handoffs, _ = auth_host.hand_off_pending(worker)
    # The user returns in the gap between the worker stopping and the bridge
    # serving: the request waits on the socket's backlog.
    answered: list[int] = []
    user = threading.Thread(
        target=lambda: answered.append(urlopen(urls[0], timeout=20).status)
    )
    user.start()
    bridge = Host(timeout=5, linger=10)
    assert auth_host.linger(inherited, handoffs, [notes], bridge) == [
        ("notes", "connected")
    ]
    user.join(10)
    assert answered == [200]


@pytest.mark.parametrize("echo", ["notes.write", "notes.read,notes.write"])
def test_reduced_or_comma_separated_scope_echo_still_grants(
    provider: MockProvider, monkeypatch: pytest.MonkeyPatch, echo: str
) -> None:
    real = clauz3.auth.oauth.exchange_code

    def echoed(*args: Any, **kwargs: Any) -> clauz3.auth.oauth.TokenResponse:
        token = real(*args, **kwargs)
        return clauz3.auth.oauth.TokenResponse(
            token.access_token, token.refresh_token, token.expires_in, echo
        )

    monkeypatch.setattr(clauz3.auth.oauth, "exchange_code", echoed)
    host = _host(FollowPresenter())
    spec = _spec(_manifest(provider.url))
    assert auth_host.connect(spec, "write", host) == "connected"
    grant = host.store.get("notes")
    assert grant is not None and grant.scopes == ("read", "write")


def test_widening_scopes_keeps_the_new_tokens_on_a_whole_client_revoker(
    provider: MockProvider, tmp_path: Path
) -> None:
    """Re-consent through the same library must not revoke at the provider.

    Revoking the replaced grant after the new exchange would, on a provider
    that revokes every token of the client (Google), kill the new tokens.
    """
    provider.state.revoke_whole_client = True
    host = _host(FollowPresenter())
    trusted = _library(tmp_path, "notes", _manifest(provider.url))
    spec = specs_for([trusted])["notes"]
    assert auth_host.connect(spec, "read", host) == "connected"
    assert auth_host.connect(spec, "write", host) == "connected"
    assert provider.state.revoked == []
    token = auth_host.access_token(
        "notes", effect="add_note", host=host, trusted_roots=[trusted]
    )
    assert provider.allows(token, "notes.write")
    # And a refresh still works: the new refresh token was not revoked either.
    grant = host.store.get("notes")
    assert grant is not None
    host.store.save(
        Grant(**{**grant.__dict__, "expires_at": 0.0}),
        host.store.secrets(grant) or Secrets(""),
        FileBackend(),
    )
    fresh = auth_host.access_token(
        "notes", effect="add_note", host=host, trusted_roots=[trusted]
    )
    assert provider.allows(fresh, "notes.write")


def test_keychain_failure_is_a_store_error(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import keyring
    from keyring.errors import KeyringLocked

    def locked(*args: object) -> None:
        raise KeyringLocked("locked")

    monkeypatch.setattr(keyring, "set_password", locked)
    monkeypatch.setenv("CLAUZ3_CREDENTIAL_BACKEND", "keychain")
    with pytest.raises(StoreError, match="keychain refused"):
        GrantStore().save(Grant("notes", "token", ("read",), "", 1.0), Secrets("x"))


def test_losing_a_concurrent_refresh_keeps_the_winners_grant(
    provider: MockProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trusted = _library(tmp_path, "notes", _manifest(provider.url))
    spec = specs_for([trusted])["notes"]
    host = _host(FollowPresenter())
    assert auth_host.connect(spec, "read", host) == "connected"
    grant = host.store.get("notes")
    assert grant is not None
    old = host.store.secrets(grant)
    assert old is not None
    host.store.save(Grant(**{**grant.__dict__, "expires_at": 0.0}), old, FileBackend())

    def lose(*args: Any, **kwargs: Any) -> None:
        # Another process refreshes first and saves rotated tokens; ours is
        # then refused because the old refresh token is spent.
        host.store.save(
            Grant(**{**grant.__dict__, "expires_at": None}),
            Secrets("at-winner", "rt-winner"),
            FileBackend(),
        )
        raise clauz3.auth.oauth.OAuthError("invalid_grant")

    monkeypatch.setattr(clauz3.auth.oauth, "refresh", lose)
    token = auth_host.access_token(
        "notes", effect="list_notes", host=host, trusted_roots=[trusted]
    )
    assert token == "at-winner"
    assert host.store.get("notes") is not None


def test_transient_provider_errors_are_not_connected() -> None:
    from urllib.request import urlopen

    spec = _spec(_manifest("http://127.0.0.1:1"))
    with LocalCallbackReceiver() as receiver:
        handoff = auth_host.Handoff(
            "notes", "read", "st", "g", ("read",), "c", receiver.redirect_uri, None
        )
        flow = auth_host.resume(spec, handoff, receiver, _host(None))
        urlopen(receiver.redirect_uri + "?state=st&error=server_error", timeout=5)
        assert flow.attempt(1) == "not_connected"


def test_malformed_token_post_is_refused_cleanly() -> None:
    import http.client

    from clauz3.auth.consent import TokenPrompt

    with LocalCallbackReceiver() as receiver:
        receiver.token_page("st", TokenPrompt("N", "Grant N read", "Make one"))
        host, port = receiver.base_url.removeprefix("http://").split(":")
        connection = http.client.HTTPConnection(host, int(port), timeout=5)
        connection.request(
            "POST", "/token", body=b"\xff\xfe", headers={"Content-Length": "bogus"}
        )
        assert connection.getresponse().status == 404
        connection.close()


def test_lock_file_symlink_is_refused(home: Path, tmp_path: Path) -> None:
    home.mkdir()
    target = tmp_path / "elsewhere"
    target.write_text("")
    (home / "connections.json.lock").symlink_to(target)
    with pytest.raises(StoreError, match="symbolic link"):
        GrantStore().save(Grant("n", "token", ("read",), "", 1.0), Secrets("x"))


def test_token_paste_from_the_workers_page_is_accepted_by_the_bridge(
    provider: MockProvider, tmp_path: Path, inherited: Any
) -> None:
    import re
    import threading
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    provider.state.personal_tokens.add("pat-late")
    trusted = _library(
        tmp_path, "notes", _manifest(provider.url, **_token_auth(provider.url))
    )
    spec = specs_for([trusted])["notes"]
    urls: list[str] = []

    class Record:
        def present(self, url: str, *, grant: str) -> None:
            urls.append(url)

    worker = Host(presenter=Record(), timeout=0.05, linger=600)
    assert auth_host.connect(spec, "read", worker) == "not_connected"
    # The user opens the token page while the worker still serves it...
    with urlopen(urls[0], timeout=10) as page:
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.read().decode())
    assert nonce is not None
    handoffs, _ = auth_host.hand_off_pending(worker)
    assert handoffs[0]["nonce"] == nonce.group(1)

    # ...and submits it after the bridge took over.
    bridge = Host(timeout=5, linger=15)
    results: list[list[tuple[str, str]]] = []
    thread = threading.Thread(
        target=lambda: results.append(
            auth_host.linger(inherited, handoffs, [trusted], bridge)
        )
    )
    thread.start()
    state = urls[0].split("state=")[1]
    form = {"state": state, "nonce": nonce.group(1), "token": "pat-late"}
    request = Request(
        urls[0].split("?")[0], data=urlencode(form | {"action": "save"}).encode()
    )
    assert urlopen(request, timeout=10).status == 200
    thread.join(20)
    assert results == [[("notes", "connected")]]
    grant = bridge.store.get("notes")
    assert grant is not None
    assert bridge.store.secrets(grant) == Secrets("pat-late")


def test_another_library_asking_and_being_denied_keeps_the_existing_grant(
    tmp_path: Path,
) -> None:
    with MockProvider() as first, MockProvider() as second:
        one = _library(tmp_path / "a", "notes", _manifest(first.url))
        two = _library(tmp_path / "b", "other_notes", _manifest(second.url))
        host = _host(FollowPresenter())
        spec_one = specs_for([one])["notes"]
        assert auth_host.connect(spec_one, "read", host) == "connected"
        second.state.decision = "deny"
        assert auth_host.connect(specs_for([two])["notes"], "read", host) == "denied"
        assert first.state.revoked == []
        assert auth_host.connection_status(spec_one, host.store)["connected"]
