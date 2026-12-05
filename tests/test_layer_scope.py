"""A proof loads only the trusted roots its program can reach (layer_scope)."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import cast

import pytest
from _pytest.monkeypatch import MonkeyPatch

from clauz3.approvals.client import MockApprovalServer
from clauz3.approvals.receipts import SIGNING_KEY_ENV, VERIFY_KEY_ENV, generate_keypair
from clauz3.layer_scope import reachable_roots
from clauz3.libraries.install import install_library
from clauz3.runner import discover_trusted_roots, run_source

STDLIB = ("filesystem", "gh", "git", "rsync", "web_fetch", "web_search")

BARE = "def main() -> None:\n    print(3 + 3)\n"

GUARDED = """import clauz3
from cz3tools.filesystem.trusted import contracts as filesystem

@clauz3.guarantee(filesystem.no_reads())
@clauz3.guarantee(filesystem.read_only())
def main() -> None:
    print(3 + 3)
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


def layer(project: Path, domain: str, effects: str = "", **files: str) -> Path:
    """A ``cz3tools/<domain>/trusted`` root with one effect and extra files."""
    root = project / "cz3tools" / domain / "trusted"
    write(root / "__init__.py", "")
    write(
        root / "effects.py",
        effects
        or f"""\
        import clauz3

        @clauz3.trusted
        def {domain}_call() -> None:
            pass
        """,
    )
    for name, text in files.items():
        write(root / f"{name}.py", text)
    return root


def names(roots: list[Path]) -> list[str]:
    return [root.parent.name for root in roots]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    for domain in ("alpha", "beta", "gamma"):
        layer(tmp_path, domain)
    return tmp_path


def reach(project: Path, source: str) -> list[str]:
    roots = discover_trusted_roots(import_roots=[project])
    return names(reachable_roots(source, trusted_roots=roots, import_roots=[project]))


def test_program_without_imports_needs_no_library(project: Path) -> None:
    assert reach(project, BARE) == []


@pytest.mark.parametrize(
    "imports",
    [
        "from cz3tools.beta.trusted.effects import beta_call",
        "import cz3tools.beta.trusted.effects",
        "from cz3tools.beta.trusted import effects",
        "from cz3tools.beta import trusted",
        # The legacy alias names the same root.
        "from tools.beta.trusted.effects import beta_call",
    ],
)
def test_imported_root_is_kept(project: Path, imports: str) -> None:
    assert reach(project, f"{imports}\ndef main() -> None:\n    pass\n") == ["beta"]


def test_trusted_imports_are_followed_transitively(project: Path) -> None:
    write(
        project / "cz3tools/alpha/trusted/contracts.py",
        "from cz3tools.beta.trusted.effects import beta_call\n",
    )
    source = "from cz3tools.alpha.trusted import contracts\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "beta"]


def test_relative_imports_inside_a_root_resolve(project: Path) -> None:
    write(project / "cz3tools/alpha/trusted/contracts.py", "from . import effects\n")
    write(
        project / "cz3tools/alpha/trusted/helpers.py",
        "from ...gamma.trusted import effects\n",
    )
    source = "from cz3tools.alpha.trusted import contracts\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "gamma"]


def test_parent_package_initializers_are_followed(project: Path) -> None:
    # Importing cz3tools.alpha.trusted runs cz3tools/alpha/__init__.py first.
    write(project / "cz3tools/alpha/__init__.py", "import cz3tools.gamma.trusted\n")
    source = "from cz3tools.alpha.trusted import effects\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "gamma"]


def test_helper_modules_outside_roots_are_followed(project: Path) -> None:
    write(
        project / "cz3tools/alpha/trusted/contracts.py",
        "from shared_rules import RULE\n",
    )
    write(project / "shared_rules.py", "from cz3tools.beta.trusted import effects\n")
    source = "from cz3tools.alpha.trusted import contracts\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "beta"]


def test_effects_named_by_string_pull_in_their_root(project: Path) -> None:
    # Relations address effects by bare name, without importing them.
    write(
        project / "cz3tools/alpha/trusted/contracts.py",
        """\
        from clauz3.spec import contract, effect

        @contract
        def quiet():
            return effect("gamma_call").count() == 0
        """,
    )
    source = "from cz3tools.alpha.trusted import contracts\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "gamma"]


def test_policy_roots_and_their_triggers_always_load(project: Path) -> None:
    # An unresolved call activates every policy, so policies always load,
    # with whatever effects their triggers name.
    write(
        project / "cz3tools/beta/trusted/policy.py",
        """\
        from clauz3.policy import domain_policy

        POLICY = domain_policy(when_used="gamma_call")
        """,
    )
    assert reach(project, BARE) == ["beta", "gamma"]


@pytest.mark.parametrize(
    "registration",
    [
        "import clauz3\n@clauz3.solver('builtins.len')\ndef model(): pass\n",
        "from clauz3 import solver\n",
        "from clauz3._vendor.deal_solver._funcs._registry import register\n",
    ],
)
def test_solver_model_registrations_always_load(
    project: Path, registration: str
) -> None:
    # A model is found by the callee's qualified name, imported or not.
    write(project / "cz3tools/gamma/trusted/models.py", registration)
    assert reach(project, BARE) == ["gamma"]


def test_out_of_root_plugin_registrations_keep_their_importing_root(
    project: Path,
) -> None:
    # gamma owns a plugin module outside every root; the plugin registers a
    # model, which applies to every program, so gamma must load.
    write(project / "cz3tools/gamma/trusted/__init__.py", "import plugins.models\n")
    write(project / "plugins/__init__.py", "")
    write(
        project / "plugins/models.py",
        "import clauz3\n@clauz3.solver('builtins.len')\ndef model(): pass\n",
    )
    assert reach(project, BARE) == ["gamma"]


def test_out_of_root_helpers_naming_effects_pull_in_providers(
    project: Path,
) -> None:
    write(
        project / "cz3tools/alpha/trusted/contracts.py",
        "from shared_rules import QUIET\n",
    )
    write(
        project / "shared_rules.py",
        "from clauz3.spec import effect\nQUIET = effect('beta_call').count() == 0\n",
    )
    source = "from cz3tools.alpha.trusted import contracts\ndef main(): pass\n"
    assert reach(project, source) == ["alpha", "beta"]


def test_missing_roots_are_kept_so_loading_reports_them(project: Path) -> None:
    missing = project / "cz3tools/absent/trusted"
    roots = [*discover_trusted_roots(import_roots=[project]), missing]
    assert reachable_roots(BARE, trusted_roots=roots, import_roots=[project]) == [
        missing
    ]


def test_legacy_alias_that_depends_on_skipped_roots_keeps_every_root(
    tmp_path: Path,
) -> None:
    # tools.alpha.trusted is admitted as an alias of cz3tools/alpha only
    # because the tools/ directory holds trusted roots of its own; without
    # them the alias would stop being importable, so nothing is skipped.
    layer(tmp_path, "alpha")
    beta = tmp_path / "tools/beta/trusted"
    write(beta / "__init__.py", "")
    write(beta / "effects.py", "")
    roots = [tmp_path / "cz3tools/alpha/trusted", beta]
    source = "from tools.alpha.trusted import effects\ndef main(): pass\n"
    kept = reachable_roots(source, trusted_roots=roots, import_roots=[tmp_path])
    assert kept == roots


def test_unnameable_roots_are_always_kept(
    tmp_path_factory: pytest.TempPathFactory, project: Path
) -> None:
    outside = tmp_path_factory.mktemp("loose") / "trusted"
    write(outside / "effects.py", "")
    roots = [*discover_trusted_roots(import_roots=[project]), outside]
    kept = reachable_roots(BARE, trusted_roots=roots, import_roots=[project])
    assert kept == [outside]


def _provision(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    signing, verify = generate_keypair()
    monkeypatch.setenv(SIGNING_KEY_ENV, signing)
    monkeypatch.setenv(VERIFY_KEY_ENV, verify)
    monkeypatch.setenv("CLAUZ3_CACHE", str(tmp_path / "cache"))


def test_broken_unused_library_cannot_refuse_and_request_names_whole_layer(
    project: Path, monkeypatch: MonkeyPatch
) -> None:
    write(project / "cz3tools/gamma/trusted/broken.py", "import does_not_exist\n")
    _provision(monkeypatch, project)
    roots = discover_trusted_roots(import_roots=[project])
    source = (
        "from cz3tools.alpha.trusted.effects import alpha_call\n"
        "def main() -> None:\n    alpha_call()\n"
    )
    with MockApprovalServer(config={"decision": "approved_once"}) as server:
        outcome = run_source(
            source,
            source_name="alpha.py",
            trusted_roots=roots,
            import_roots=[project],
            approval_service_url=server.url,
        )
    assert [name for name, _, _ in outcome.effects] == [
        "cz3tools.alpha.trusted.effects.alpha_call"
    ]
    # The service matches the operator's complete layer, not the subset.
    assert outcome.request["trusted_roots"] == [str(root) for root in roots]


def test_using_the_broken_library_still_refuses(
    project: Path, monkeypatch: MonkeyPatch
) -> None:
    from clauz3.runner import RunConfigError

    write(project / "cz3tools/gamma/trusted/broken.py", "import does_not_exist\n")
    _provision(monkeypatch, project)
    source = (
        "from cz3tools.gamma.trusted.effects import gamma_call\n"
        "def main() -> None:\n    gamma_call()\n"
    )
    with (
        MockApprovalServer(config={"decision": "approved_once"}) as server,
        pytest.raises(RunConfigError, match="does_not_exist"),
    ):
        run_source(
            source,
            source_name="gamma.py",
            trusted_roots=discover_trusted_roots(import_roots=[project]),
            import_roots=[project],
            approval_service_url=server.url,
        )
    assert server.requests == []


def test_a_non_literal_name_for_a_skipped_effect_refuses(
    project: Path, monkeypatch: MonkeyPatch
) -> None:
    """The scan sees only literal names; anything else must fail closed.

    alpha names beta's effect through a variable, so beta is skipped and the
    relation's name is checked against a layer without it: a refusal before
    approval that names the cause, never a proof with the relation silently
    dropped. (With every root loaded this program proves.)
    """
    from clauz3._vendor.deal_solver import Conclusion
    from clauz3.runner import RunProofError

    write(
        project / "cz3tools/alpha/trusted/contracts.py",
        """\
        from clauz3.spec import contract, effect

        NAME = "beta" + "_call"

        @contract
        def quiet():
            return effect(NAME).count() <= 0
        """,
    )
    _provision(monkeypatch, project)
    source = (
        "import clauz3\n"
        "from cz3tools.alpha.trusted import contracts\n"
        "@clauz3.guarantee(contracts.quiet())\n"
        "def main() -> None:\n    pass\n"
    )
    with (
        MockApprovalServer(config={"decision": "approved_once"}) as server,
        pytest.raises(RunProofError) as refused,
    ):
        run_source(
            source,
            source_name="quiet.py",
            trusted_roots=discover_trusted_roots(import_roots=[project]),
            import_roots=[project],
            approval_service_url=server.url,
        )
    assert server.requests == []
    [result] = refused.value.proofs
    assert result.proof.conclusion == Conclusion.SKIP
    assert "names 'beta_call', which is not a trusted effect" in str(result.proof.error)


#: Measures one proof in a fresh process, as the session worker does, in CPU
#: seconds so machine load does not change the number.
PROVE_ONCE = """
import json, sys, time
from pathlib import Path
from typing import cast
from clauz3.approvals.client import ApprovalServiceError
from clauz3.libraries.layout import expand_import_roots
from clauz3.runner import discover_trusted_roots, run_source

project, source = Path(sys.argv[1]), sys.stdin.read()
imports = expand_import_roots([project])
roots = discover_trusted_roots(import_roots=imports)
start = time.process_time()
try:
    run_source(source, source_name="<agent>", trusted_roots=roots,
               import_roots=imports, approval_service_url="http://127.0.0.1:9")
except ApprovalServiceError:
    pass  # The proof finished; nothing listens for the approval request.
print(json.dumps({
    "cpu": time.process_time() - start,
    "roots": len(roots),
    "loaded": sorted({n.split(".")[1] for n in sys.modules
                      if n.startswith("cz3tools.") and n.count(".") >= 1}),
}))
"""


@pytest.fixture(scope="module")
def stdlib_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project = tmp_path_factory.mktemp("stdlib-project")
    for name in STDLIB:
        install_library(f"stdlib:{name}", into=project)
    return project


def prove_once(project: Path, source: str) -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, "-c", PROVE_ONCE, str(project)],
        input=source,
        capture_output=True,
        text=True,
        check=True,
        timeout=600,
    )
    return json.loads(result.stdout.splitlines()[-1])  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    "source,loaded,bound",
    [
        # Before narrowing: about 1.4s CPU and every library loaded.
        (BARE, [], 0.8),
        # Before narrowing: about 2.3s CPU. The filesystem contracts remain,
        # so the structural check is what pins this case; the bound is a cap.
        (GUARDED, ["filesystem"], 5.0),
    ],
    ids=["no-imports", "filesystem-guarantees"],
)
def test_effect_free_programs_prove_fast(
    stdlib_project: Path, source: str, loaded: list[str], bound: float
) -> None:
    measured = prove_once(stdlib_project, source)
    assert measured["roots"] == len(STDLIB)
    assert measured["loaded"] == loaded
    # Generous: CPU time measured today is 0.17s and 1.5s respectively.
    assert cast(float, measured["cpu"]) < bound, measured
