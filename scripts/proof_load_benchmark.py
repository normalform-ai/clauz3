"""Prove a trivial program through the session worker while every core is busy.

Reproduces a heavily loaded laptop (load average far above the core count):
CPU burners run on every core while the worker that ``clauz3 ui`` uses proves
a six-line program with two filesystem guarantees. Each run reports wall time,
the worker's CPU time and how the proof ended. No approval service is
configured, so a proved program stops at the approval request; that is the
end of the proof and nothing executes.

    uv run python scripts/proof_load_benchmark.py --burners-per-core 4 --runs 3

Exits 1 when any run hits a proof deadline or does not prove.
"""

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROGRAM = """\
import clauz3
from cz3tools.filesystem.trusted import contracts as rules


@clauz3.guarantee(rules.no_reads())
@clauz3.guarantee(rules.read_only())
def main():
    result = {a} + {a}
    print("{a}+{a} =", result)
"""


def burners(count: int) -> list[subprocess.Popen[bytes]]:
    return [
        subprocess.Popen([sys.executable, "-c", "while True: pass"])
        for _ in range(count)
    ]


async def ignore(_record: dict[str, object]) -> None:
    return None


def prove_once(project: Path, value: int) -> dict[str, object]:
    from clauz3.sessions.runs import Runs

    trusted = project / ".clauz3/cz3tools/filesystem/trusted"
    runs = Runs(project, [trusted])
    started = time.monotonic()
    asyncio.run(runs.run(PROGRAM.format(a=value), ignore))
    record = runs.status()[0]
    proved = record.get("conclusion") == "proved!" and not record.get("deadline")
    return {
        "wall": round(time.monotonic() - started, 1),
        "cpu": record.get("cpu_seconds"),
        "phase": record.get("phase"),
        "deadline": record.get("deadline"),
        "proved": proved,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--burners-per-core", type=int, default=2)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args(argv)
    cores = os.cpu_count() or 1
    # The worker reads its budgets from the environment of the bridge.
    os.environ.pop("CLAUZ3_APPROVAL_SERVICE", None)
    with tempfile.TemporaryDirectory(prefix="clauz3-load-") as directory:
        project = Path(directory)
        subprocess.run(
            [sys.executable, "-m", "clauz3", "install", "stdlib:filesystem"],
            cwd=project,
            check=True,
            capture_output=True,
        )
        load = burners(cores * args.burners_per_core)
        try:
            time.sleep(1)  # Let the scheduler fill every core.
            results = [prove_once(project, 3 + run) for run in range(args.runs)]
        finally:
            for process in load:
                process.kill()
                process.wait()
    load_average = getattr(os, "getloadavg", None)  # Unix only
    print(
        f"{cores} cores, {cores * args.burners_per_core} burners"
        + (f", load average {load_average()[0]:.0f}" if load_average else "")
    )
    for result in results:
        print(result)
    return 0 if all(result["proved"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
