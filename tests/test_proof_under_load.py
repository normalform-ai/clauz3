"""Proofs on a loaded host: CPU-time budgets, stretched solver timeouts, less work.

The opt-in ``load`` test runs ``scripts/proof_load_benchmark.py``: CPU burners
on every core while the session worker proves a trivial program.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from clauz3 import prover
from clauz3.diagnostics import proof
from clauz3.prover import prove_path

ROOT = Path(__file__).resolve().parents[1]
FILESYSTEM = ROOT / "src/clauz3/stdlib/filesystem"
TRUSTED = FILESYSTEM / "cz3tools/filesystem/trusted"
PROGRAM = """\
import clauz3
from cz3tools.filesystem.trusted import contracts as rules


@clauz3.guarantee(rules.no_reads())
@clauz3.guarantee(rules.read_only())
def main():
    result = 3 + 3
    print("3+3 =", result)
"""


def starved(share: float, budget: float = 30.0) -> proof.Monitor:
    """A monitor whose proof has had ``share`` of a core for the last 10 s."""
    monitor = proof.Monitor(time.process_time() + budget, lambda _: None)
    monitor.wall_started = time.monotonic() - 10
    monitor.cpu_started = time.process_time() - 10 * share
    return monitor


def test_proof_doctests() -> None:
    import doctest

    result = doctest.testmod(proof)
    assert result.attempted and not result.failed


def test_solver_timeouts_stretch_with_the_cpu_share() -> None:
    """Z3 times out in wall time; a starved proof keeps an idle core's CPU time."""
    with proof.monitoring(starved(0.1)):
        assert 9_000 < proof.solver_timeout_ms(1000) <= 10_100
    with proof.monitoring(starved(1.0)):
        assert 900 < proof.solver_timeout_ms(1000) <= 1_100
    # Never past the CPU budget left: 0.5 s of CPU is about 5 s of wall here.
    with proof.monitoring(starved(0.1, budget=0.5)):
        assert proof.solver_timeout_ms(5000) <= 5_100
    # A stalled proof stretches no further than MIN_CPU_SHARE allows.
    with proof.monitoring(starved(0.0)):
        assert proof.solver_timeout_ms(100) <= 100 / proof.MIN_CPU_SHARE + 1


def test_spent_budget_still_refuses_however_starved() -> None:
    with (
        proof.monitoring(starved(0.01, budget=-1)),
        pytest.raises(proof.ProofDeadlineExceeded),
    ):
        proof.solver_timeout_ms(5000)


def test_a_proof_loads_the_trusted_layer_once_per_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Module-level checks and the proof each load it; nested windows reuse it."""
    entry = tmp_path / "three.py"
    entry.write_text(PROGRAM)
    loads: list[object] = []
    load = prover._load_trusted_modules

    def counted(*args: object, **kwargs: object) -> set[str]:
        loads.append(args)
        return load(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(prover, "_load_trusted_modules", counted)
    for expected in (2, 4):
        [result] = prove_path(entry, trusted_roots=[TRUSTED], import_roots=[FILESYSTEM])
        assert result.proof.conclusion.value == "proved!"
        # Separate proofs still load and check the layer afresh.
        assert len(loads) == expected


def test_a_nested_window_on_another_layer_is_refused(tmp_path: Path) -> None:
    other = tmp_path / "cz3tools/other/trusted"
    other.mkdir(parents=True)
    with (
        prover._trusted_layer_context([TRUSTED], [FILESYSTEM]),
        pytest.raises(prover.ProverConfigError, match="incompatible nested"),
        prover._trusted_layer_context([other], [tmp_path]),
    ):
        pass


def test_proof_workers_skip_the_service_and_schema_imports() -> None:
    """The worker imports the CLI; FastAPI and jsonschema cost it CPU for nothing."""
    loaded = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, clauz3.sessions.worker; "
            "print(sorted({'fastapi', 'jsonschema'} & set(sys.modules)))",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert loaded == "[]"


@pytest.mark.load
def test_trivial_program_proves_with_every_core_busy() -> None:
    script = ROOT / "scripts/proof_load_benchmark.py"
    burners = os.environ.get("CLAUZ3_LOAD_BURNERS_PER_CORE", "4")
    completed = subprocess.run(
        [sys.executable, str(script), "--burners-per-core", burners, "--runs", "2"],
        capture_output=True,
        text=True,
    )
    print(completed.stdout, completed.stderr)
    assert completed.returncode == 0
