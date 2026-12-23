"""Regressions from real use: legacy libraries, broken layers and stray tools/.

A user-wide store held a Slack library in the pre-``cz3tools`` layout, whose
modules import ``tools.slack.trusted.*``. Selecting it in the Libraries view
put it under ``.clauz3/cz3tools/slack/``, where those imports fail, and every
program was then refused with a bare "No module named 'tools'".
``tests/fixtures/legacy_slack`` is a reduced copy of that library.
"""

import doctest
import shutil
from pathlib import Path
from types import ModuleType

import pytest

from clauz3._vendor import deal_solver
from clauz3.cli import main
from clauz3.interp import import_bindings
from clauz3.libraries import discovery, health, install, layout, registry
from clauz3.libraries.discovery import library_records
from clauz3.libraries.health import layer_problem, library_problems
from clauz3.libraries.install import InstallError, install_layer, install_library
from clauz3.libraries.layout import expand_import_roots
from clauz3.libraries.workspace import WorkspaceLibraries
from clauz3.prover import ProverConfigError, prove_path

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SLACK = ROOT / "tests/fixtures/legacy_slack"

#: Uses only ``env``: the Slack library is selected but never imported.
ENV_ONLY = (
    "import clauz3\n"
    "from cz3tools.env.trusted.effects import read_env\n\n"
    "def main() -> None:\n"
    '    read_env("HOME")\n'
)

SLACK_PREVIEW = (
    "import clauz3\n"
    "from cz3tools.slack.trusted import contracts as slack\n"
    "from cz3tools.slack.trusted.effects import slack_send_message\n\n"
    "@clauz3.guarantee(slack.dry_run_only())\n"
    "def main() -> None:\n"
    '    slack_send_message("#general", "hi", dry_run=True)\n'
)


@pytest.mark.parametrize(
    "module", [health, layout, discovery, install, import_bindings, registry]
)
def test_doctests(module: ModuleType) -> None:
    result = doctest.testmod(module, optionflags=doctest.NORMALIZE_WHITESPACE)
    assert result.failed == 0


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A user-wide store holding the legacy Slack library."""
    root = tmp_path / "global"
    monkeypatch.setenv("CLAUZ3_HOME", str(root))
    install_library(str(LEGACY_SLACK), into=root, globally=True)
    assert (root / "tools/slack/trusted").is_dir()
    return root


@pytest.fixture
def manager(tmp_path: Path, store: Path) -> WorkspaceLibraries:
    project = tmp_path / "project"
    project.mkdir()
    return WorkspaceLibraries(project, tmp_path / "state", [])


def _install(
    manager: WorkspaceLibraries, source: str, action: str = "install"
) -> list[str]:
    review = manager.prepare(action, source, "")
    manager.apply(review["id"], [])
    return list(review["warnings"])


def _prove(project: Path, source: str, domains: list[str]) -> deal_solver.Conclusion:
    entry = project / "plan.py"
    entry.write_text(source)
    roots = [layout.domain_path(project, d) / "trusted" for d in domains]
    (result,) = prove_path(
        entry, trusted_roots=roots, import_roots=expand_import_roots([project])
    )
    return result.proof.conclusion


def _cz3tools_copy(tmp_path: Path) -> Path:
    """The same library migrated to the cz3tools/ layout."""
    source = tmp_path / "migrated"
    shutil.copytree(LEGACY_SLACK / "tools", source / "cz3tools")
    for path in (source / "cz3tools").rglob("*.py"):
        path.write_text(path.read_text().replace("tools.slack", "cz3tools.slack"))
    return source


def test_legacy_store_library_is_reported_in_the_catalogue(store: Path) -> None:
    (record,) = [
        r for r in library_records(Path.cwd()) if r["source"] == "global:slack"
    ]
    (warning,) = record["warnings"]
    assert "old tools/ layout" in warning
    assert f"clauz3 install -g {LEGACY_SLACK} --force" in warning


def test_selecting_a_legacy_store_library_keeps_its_imports_working(
    manager: WorkspaceLibraries,
) -> None:
    (warning,) = _install(manager, "global:slack")
    assert "old tools/ layout" in warning
    project = manager.project
    installed = project / ".clauz3/tools/slack"
    assert not (project / ".clauz3/cz3tools/slack").exists()
    for path in (LEGACY_SLACK / "tools/slack").rglob("*.py"):
        relative = path.relative_to(LEGACY_SLACK / "tools/slack")
        assert (installed / relative).read_bytes() == path.read_bytes()
    _install(manager, "stdlib:env")
    assert library_problems(project, ["env", "slack"]) == {}
    # Programs import it by its canonical name, through the legacy alias.
    assert _prove(project, SLACK_PREVIEW, ["env", "slack"]) == deal_solver.Conclusion.OK
    assert _prove(project, ENV_ONLY, ["env", "slack"]) == deal_solver.Conclusion.OK


def test_updating_a_legacy_library_moves_it_to_cz3tools(
    manager: WorkspaceLibraries, store: Path, tmp_path: Path
) -> None:
    _install(manager, "global:slack")
    _migrate_in_store(store, tmp_path)
    assert not (store / "tools/slack").exists()
    assert _install(manager, "global:slack", action="update") == [
        "slack moves from .clauz3/tools/slack to .clauz3/cz3tools/slack; "
        "the old copy is kept with the backup."
    ]
    project = manager.project
    assert (project / ".clauz3/cz3tools/slack/trusted/effects.py").is_file()
    assert not (project / ".clauz3/tools/slack").exists()
    assert _prove(project, SLACK_PREVIEW, ["slack"]) == deal_solver.Conclusion.OK


def _migrate_in_store(store: Path, tmp_path: Path) -> None:
    install_library(
        str(_cz3tools_copy(tmp_path)), into=store, globally=True, force=True
    )


def test_a_copy_planted_at_the_new_location_after_review_is_refused(
    manager: WorkspaceLibraries, store: Path, tmp_path: Path
) -> None:
    _install(manager, "global:slack")
    _migrate_in_store(store, tmp_path)
    review = manager.prepare("update", "global:slack", "")
    planted = manager.project / ".clauz3/cz3tools/slack/trusted"
    planted.mkdir(parents=True)
    (planted / "mine.py").write_text("# keep")
    with pytest.raises(ValueError, match="changed after review"):
        manager.apply(review["id"], [])
    assert (planted / "mine.py").read_text() == "# keep"
    assert (manager.project / ".clauz3/tools/slack/trusted/effects.py").is_file()


def test_a_failed_move_restores_the_legacy_copy(
    manager: WorkspaceLibraries,
    store: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(manager, "global:slack")
    _migrate_in_store(store, tmp_path)
    review = manager.prepare("update", "global:slack", "")
    project = manager.project
    real_rename = Path.rename

    def fail_into_cz3tools(path: Path, target: str | Path) -> Path:
        if Path(target) == project / ".clauz3/cz3tools/slack":
            raise OSError("disk write failed")
        return real_rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_into_cz3tools)
    with pytest.raises(OSError, match="disk write failed"):
        manager.apply(review["id"], [])
    restored = project / ".clauz3/tools/slack/trusted/effects.py"
    original = LEGACY_SLACK / "tools/slack/trusted/effects.py"
    assert restored.read_bytes() == original.read_bytes()
    assert not (project / ".clauz3/cz3tools/slack").exists()


def _legacy_org(root: Path, package: str, domains: list[str]) -> Path:
    """An ``acme`` org library built from the Slack fixture."""
    for domain in domains:
        target = root / package / "acme" / domain
        shutil.copytree(LEGACY_SLACK / "tools/slack", target)
        manifest = target / "clauz3.yaml"
        manifest.write_text(
            manifest.read_text().replace("name: slack", f"name: acme/{domain}")
        )
        for path in target.rglob("*.py"):
            path.write_text(
                path.read_text().replace("tools.slack", f"{package}.acme.{domain}")
            )
    return root


def test_a_move_that_would_split_an_org_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "global"
    monkeypatch.setenv("CLAUZ3_HOME", str(store))
    legacy = _legacy_org(tmp_path / "legacy", "tools", ["lims", "other"])
    install_library(str(legacy), into=store, globally=True)
    project = tmp_path / "project"
    project.mkdir()
    manager = WorkspaceLibraries(project, tmp_path / "state", [])
    _install(manager, "global:acme/lims")
    _install(manager, "global:acme/other")
    migrated = _legacy_org(tmp_path / "migrated", "cz3tools", ["lims"])
    install_library(str(migrated), into=store, globally=True, force=True)
    with pytest.raises(ValueError, match="acme/other would stay in .clauz3/tools"):
        manager.prepare("update", "global:acme/lims", "")


def test_a_multi_domain_org_library_moves_to_cz3tools_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Domains updated in one review move together, so none is left behind."""
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "global"))
    source = _legacy_org(tmp_path / "acme", "tools", ["lims", "other"])
    project = tmp_path / "project"
    project.mkdir()
    install_library(str(source), into=project)
    shutil.rmtree(source / "tools")
    _legacy_org(source, "cz3tools", ["lims", "other"])
    manager = WorkspaceLibraries(project, tmp_path / "state", [])
    review = manager.prepare("update", str(source.resolve()), "")
    assert review["domains"] == ["acme/lims", "acme/other"]
    manager.apply(review["id"], [])
    for domain in ("lims", "other"):
        assert (project / f".clauz3/cz3tools/acme/{domain}/trusted").is_dir()
    assert not list((project / ".clauz3/tools").rglob("*.py"))
    # Both copies of the fixture define the same effect name: prove each alone.
    for domain in ("lims", "other"):
        plan = SLACK_PREVIEW.replace("cz3tools.slack", f"cz3tools.acme.{domain}")
        conclusion = _prove(project, plan, [f"acme/{domain}"])
        assert conclusion == deal_solver.Conclusion.OK


def test_layer_problem_finds_helpers_on_the_import_roots(tmp_path: Path) -> None:
    """A project-level helper the prover would import is not a problem."""
    trusted = tmp_path / "cz3tools/demo/trusted"
    trusted.mkdir(parents=True)
    (trusted / "effects.py").write_text("import shared_utils_for_demo\n")
    (tmp_path / "shared_utils_for_demo.py").write_text("VALUE = 1\n")
    assert layer_problem(trusted, [tmp_path]) is None


def test_the_refusal_names_the_file_with_the_failing_import(tmp_path: Path) -> None:
    trusted = tmp_path / "cz3tools/demo/trusted"
    trusted.mkdir(parents=True)
    (trusted / "a.py").write_text("from cz3tools.demo.trusted.b import VALUE\n")
    (trusted / "b.py").write_text("import not_a_real_module_anywhere\n\nVALUE = 1\n")
    entry = tmp_path / "plan.py"
    entry.write_text("def main() -> None:\n    pass\n")
    with pytest.raises(ProverConfigError) as refused:
        prove_path(entry, trusted_roots=[trusted], import_roots=[tmp_path])
    assert str(refused.value).startswith(
        f"Library demo cannot be loaded: {trusted.resolve()}/b.py: "
        "No module named 'not_a_real_module_anywhere'. It needs the Python package"
    )


def test_an_update_replaces_a_top_level_copy_in_place(
    manager: WorkspaceLibraries,
) -> None:
    """Older installs live at the project's top level; they stay there."""
    install_layer("stdlib:env", into=manager.project)
    project = manager.project
    (project / "cz3tools").mkdir()
    (project / ".clauz3/cz3tools/env").rename(project / "cz3tools/env")
    effects = project / "cz3tools/env/trusted/effects.py"
    effects.write_text(effects.read_text() + "# edited\n")
    assert _install(manager, "stdlib:env", action="update") == []
    assert "# edited" not in effects.read_text()
    assert not (project / ".clauz3/cz3tools/env").exists()


@pytest.fixture
def broken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The state real use left behind: the legacy layer under cz3tools/."""
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "global"))
    project = tmp_path / "project"
    project.mkdir()
    install_layer("stdlib:env", into=project)
    shutil.copytree(LEGACY_SLACK / "tools/slack", project / ".clauz3/cz3tools/slack")
    return project


def test_a_broken_library_is_named_when_an_unrelated_program_is_refused(
    broken: Path,
) -> None:
    # Fail closed: the proof covers the whole selected layer.
    with pytest.raises(ProverConfigError) as refused:
        _prove(broken, ENV_ONLY, ["env", "slack"])
    message = str(refused.value)
    assert message.startswith("Library slack cannot be loaded: ")
    assert str(broken.resolve() / ".clauz3/cz3tools/slack/trusted/") in message
    assert "uses the old tools/ layout" in message
    assert "deselected (in the Libraries view" in message
    # Without it, the same program proves.
    assert _prove(broken, ENV_ONLY, ["env"]) == deal_solver.Conclusion.OK


def test_a_broken_library_is_reported_before_any_program_runs(
    broken: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    problems = library_problems(broken, ["env", "slack"])
    assert list(problems) == ["slack"]
    assert (
        "contracts.py: No module named 'tools.slack.trusted.effects'"
        in problems["slack"]
    )
    assert "uses the old tools/ layout" in problems["slack"]

    manager = WorkspaceLibraries(broken, broken.parent / "state", [])
    assert manager.snapshot()["problems"] == problems

    monkeypatch.chdir(broken)
    assert main(["libraries", "slack"]) == 0
    assert "Problem: Library slack cannot be loaded" in capsys.readouterr().out


def test_a_clashing_layout_still_lists_libraries(
    broken: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The listing that lets you remove a copy must not fail on the clash."""
    shutil.copytree(broken / ".clauz3/cz3tools/env", broken / "cz3tools/env")
    with pytest.raises(layout.LayoutError):
        expand_import_roots([broken])
    manager = WorkspaceLibraries(broken, broken.parent / "state", [])
    assert list(manager.snapshot()["problems"]) == ["slack"]
    monkeypatch.chdir(broken)
    assert main(["libraries"]) == 0
    assert "Problem: Library slack cannot be loaded" in capsys.readouterr().out


@pytest.mark.parametrize(
    "source, expected",
    [
        ("def broken(:\n", "invalid syntax"),
        (b"x = 1\0\n", "null bytes"),
        ("from .missing import thing\n", "cz3tools.demo.trusted.missing"),
        (
            "import not_a_real_module_anywhere.sub\n",
            "It needs the Python package that provides 'not_a_real_module_anywhere'",
        ),
    ],
)
def test_layer_problem_finds_unloadable_modules(
    tmp_path: Path, source: str | bytes, expected: str
) -> None:
    trusted = tmp_path / "cz3tools/demo/trusted"
    trusted.mkdir(parents=True)
    effects = trusted / "effects.py"
    if isinstance(source, bytes):
        effects.write_bytes(source)
    else:
        effects.write_text(source)
    problem = layer_problem(trusted, [tmp_path])
    assert problem is not None
    assert problem.startswith(f"Library demo cannot be loaded: {trusted}/effects.py")
    assert expected in problem
    assert "old tools/ layout" not in problem


def test_layer_problem_reports_an_unreadable_module(tmp_path: Path) -> None:
    trusted = tmp_path / "cz3tools/demo/trusted"
    (trusted / "package.py").mkdir(parents=True)  # a directory named *.py
    effects = trusted / "effects.py"
    effects.write_text("x = 1\n")
    effects.chmod(0)
    problem = layer_problem(trusted, [tmp_path])
    effects.chmod(0o600)
    assert problem is not None
    assert "Permission denied" in problem


def test_layer_problem_ignores_imports_that_do_not_run_at_load(tmp_path: Path) -> None:
    trusted = tmp_path / "cz3tools/demo/trusted"
    trusted.mkdir(parents=True)
    (trusted / "effects.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import not_a_real_module_anywhere\n"
        "def later() -> None:\n"
        "    import also_not_real\n"
    )
    assert layer_problem(trusted, [tmp_path]) is None


@pytest.fixture
def migrated_source(tmp_path: Path) -> Path:
    """A library moved to cz3tools/ that left its old tools/ caches behind."""
    source = tmp_path / "library"
    shutil.copytree(ROOT / "src/clauz3/stdlib/env/cz3tools", source / "cz3tools")
    stale = source / "tools/env/trusted/__pycache__"
    stale.mkdir(parents=True)
    (stale / "effects.cpython-311.pyc").write_bytes(b"\0")
    (source / "tools/__pycache__").mkdir()
    return source


def test_a_tools_dir_with_only_bytecode_does_not_block_install(
    migrated_source: Path, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    installed = install_layer(migrated_source, into=project)
    assert installed.source_tools == migrated_source / "cz3tools"
    assert (project / ".clauz3/cz3tools/env/trusted/effects.py").is_file()


def test_a_tools_dir_with_source_names_the_files_in_the_way(
    migrated_source: Path, tmp_path: Path
) -> None:
    (migrated_source / "tools/env/trusted/effects.py").write_text("")
    with pytest.raises(InstallError) as refused:
        install_layer(migrated_source, into=tmp_path)
    assert str(refused.value).endswith(
        "keep one tools directory (tools/ holds tools/env/trusted/effects.py)"
    )
