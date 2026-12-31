"""The mkdocs macros that inline repo files into the docs."""

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_macros() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "docs_macros", ROOT / "docs" / "macros.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def macros(tmp_path: Path) -> dict[str, Any]:
    """The macros registered against a project rooted at ``tmp_path``."""
    registered: dict[str, Any] = {}

    def macro(fn: Any) -> Any:
        registered[fn.__name__] = fn
        return fn

    _load_macros().define_env(SimpleNamespace(project_dir=str(tmp_path), macro=macro))
    return registered


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("@g(", ["@g(1)", "@g(2)", "    @g(3)"]),
        ("def ", ["def main():"]),
    ],
)
def test_lines_starting_with(prefix: str, expected: list[str]) -> None:
    source = "import x\n@g(1)\n@g(2)\ndef main():\n    @g(3)\n"
    assert _load_macros().lines_starting_with(source, prefix) == expected


def test_include_lines_fences_matching_lines(
    tmp_path: Path, macros: dict[str, Any]
) -> None:
    (tmp_path / "case.py").write_text("import x\n@g(1)\ndef main():\n    pass\n")
    assert macros["include_lines"]("case.py", "@g(") == "```python\n@g(1)\n```"


def test_include_lines_rejects_unmatched_prefix(
    tmp_path: Path, macros: dict[str, Any]
) -> None:
    (tmp_path / "case.py").write_text("import x\n")
    with pytest.raises(ValueError, match="no line"):
        macros["include_lines"]("case.py", "@g(")


CATALOGS = sorted(path.stem for path in (ROOT / "docs/includes/cases").glob("*.yaml"))


@pytest.mark.parametrize("example", CATALOGS)
def test_docs_catalog_lists_every_case(example: str) -> None:
    """Each case has one expected outcome, which its name agrees with."""
    module = _load_macros()
    catalog = module.load_catalog(ROOT, example)
    listed = [name for cases in catalog.reasons.values() for name in cases]
    on_disk = [
        case.stem
        for case in (catalog.directory / catalog.cases).glob("*.py")
        # Fixtures for the approval policy, not proof cases.
        if not case.stem.startswith("policy_")
    ]
    assert sorted(listed) == sorted(on_disk)
    assert set(catalog.output) <= set(listed)
    for key, cases in catalog.reasons.items():
        suffix = module.OUTCOMES[key].suffix
        assert [name for name in cases if not name.endswith(suffix)] == []


def _write_catalog(root: Path, expected: str) -> None:
    (root / "docs/includes/cases").mkdir(parents=True)
    (root / "docs/includes/cases/email.yaml").write_text(
        f"directory: {ROOT / 'examples/email'}\n"
        "cases: cases\n"
        "prove: [--trusted-root, cz3tools/email/trusted]\n"
        "output: [only_bob_fail]\n"
        f"{expected}: {{only_bob_fail: Ann is not allowed.}}\n"
    )


def test_case_shows_outcome_reason_program_and_output(
    tmp_path: Path, macros: dict[str, Any]
) -> None:
    _write_catalog(tmp_path, "rejected")
    page = macros["all_cases"]("email")
    assert page.startswith("## Cases that are rejected\n\n### `only_bob_fail`")
    assert '!!! failure "Expected: rejected"\n\n    Ann is not allowed.' in page
    assert 'send_email("ann@example.com", "hi")' in page
    assert "ruff" not in page
    assert "cases/only_bob_fail.py\nmain: failed guarantee\n```" in page


def test_checker_output_refuses_an_unexpected_outcome(
    tmp_path: Path, macros: dict[str, Any]
) -> None:
    _write_catalog(tmp_path, "proves")
    with pytest.raises(ValueError, match="only_bob_fail should be 'Expected: proves'"):
        macros["checker_output"]("email", "only_bob_fail")
