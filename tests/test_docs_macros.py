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
