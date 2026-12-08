"""The docs home page quotes the prover's real output for the tennis example."""

from pathlib import Path

import pytest

from clauz3.cli import main

ROOT = Path(__file__).resolve().parents[1]
TENNIS = ROOT / "examples" / "tennis"


def test_home_page_counterexample_matches_prover(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(TENNIS)
    trusted = "cz3tools/tennis/trusted"
    case = "cases/missing_break_fail.py"
    assert main(["prove", "--trusted-root", trusted, case]) == 1
    output = capsys.readouterr().out.strip()
    assert output.startswith("main: failed guarantee. Example:")
    home = (ROOT / "docs" / "index.md").read_text()
    assert f"$ clauz3 prove --trusted-root {trusted} {case}\n{output}\n" in home
