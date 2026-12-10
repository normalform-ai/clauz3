"""The docs home page quotes the prover's output for the tennis example.

The witness values and the variable suffix depend on Z3 and on earlier proofs
in the process, so only the command, the verdict and the shape of the
counterexample (at least two slots) are pinned.
"""

from pathlib import Path

import pytest

from clauz3.cli import main

ROOT = Path(__file__).resolve().parents[1]
TENNIS = ROOT / "examples" / "tennis"
TRUSTED = "cz3tools/tennis/trusted"
CASE = "cases/missing_break_fail.py"
PREFIX = "main: failed guarantee. Example: free_slots_result_"


def _quoted_output() -> str:
    """Return the output line the home page quotes under the prove command."""
    lines = (ROOT / "docs" / "index.md").read_text().splitlines()
    command = f"$ clauz3 prove --trusted-root {TRUSTED} {CASE}"
    return lines[lines.index(command) + 1]


def test_home_page_counterexample_matches_prover(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(TENNIS)
    assert main(["prove", "--trusted-root", TRUSTED, CASE]) == 1
    output = capsys.readouterr().out.strip()
    quoted = _quoted_output()
    assert output.startswith(PREFIX)
    assert quoted.startswith(PREFIX)
    # Any club with two or more free slots within budget refutes max_bookings(1).
    assert output.count("Slot(") >= 2
    assert quoted.count("Slot(") == 2
