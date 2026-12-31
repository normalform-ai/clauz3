"""The documented negative example: a proof that holds over a buggy effect body."""

import os
from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3.lint import SHELL_CODE, lint_file
from clauz3.prover import prove_path

ROOT = Path(__file__).resolve().parents[1]
LAYER = ROOT / "tests/fixtures/unsound_shell"
EFFECTS = LAYER / "unsoundtrusted/effects.py"

TRUSTED = sorted(
    path
    for pattern in ("examples/**/trusted/**/*.py", "src/clauz3/**/trusted/**/*.py")
    for path in ROOT.glob(pattern)
)


@pytest.mark.skipif(os.name != "posix", reason="the stub's command is POSIX shell")
def test_the_proof_holds_but_the_effect_writes_a_second_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [result] = prove_path(
        LAYER / "cases/extra_command_pass.py",
        trusted_roots=[LAYER / "unsoundtrusted"],
        import_roots=[LAYER],
    )
    assert result.proof.conclusion is Conclusion.OK
    assert "guarantee" in result.proof.description

    # The prover never ran the body. Run it, and a second file appears.
    monkeypatch.syspath_prepend(str(LAYER))
    monkeypatch.chdir(tmp_path)
    from unsoundtrusted.effects import write_note

    write_note("note.txt; touch extra.txt", "hello")
    assert {path.name for path in tmp_path.iterdir()} == {"note.txt", "extra.txt"}


def test_the_shell_check_covers_examples_and_bundled_libraries() -> None:
    """An empty glob would skip the check below instead of failing it."""
    for folder in ("examples", "src/clauz3/stdlib", "src/clauz3/tutorials"):
        assert any(path.is_relative_to(ROOT / folder) for path in TRUSTED), folder


def test_lint_reports_the_unsound_stub() -> None:
    assert SHELL_CODE in [violation.code for violation in lint_file(EFFECTS)]


@pytest.mark.parametrize("path", TRUSTED, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_trusted_layer_uses_a_shell(path: Path) -> None:
    """Every trusted file, helpers included, not only each ``effects.py``."""
    assert [v.format() for v in lint_file(path) if v.code == SHELL_CODE] == []


@pytest.mark.parametrize(
    "body, value",
    [
        ("subprocess.run(command, shell=True)", "shell="),
        ("subprocess.run(command, shell=use_shell)", "shell="),
        ("sp.Popen(command, shell=1)", "shell="),
        ("os.system(command)", "os.system"),
        ("popen(command)", "os.popen"),
        ("subprocess.getoutput(command)", "subprocess.getoutput"),
        ("subprocess.run(['/bin/bash', '-lc', command])", "bash -c"),
        ("subprocess.run(['cmd.exe', '/C', command])", "cmd -c"),
        ("subprocess.run(['CMD.EXE', '/k', command])", "cmd -c"),
        ("subprocess.run(['env', 'sh', '-c', command])", "sh -c"),
        ("subprocess.run(['pwsh', '-EncodedCommand', command])", "pwsh -c"),
        ("subprocess.run(command, **use_shell)", "**options"),
    ],
)
def test_lint_finds_each_way_to_reach_a_shell(
    tmp_path: Path, body: str, value: str
) -> None:
    source = tmp_path / "effects.py"
    source.write_text(
        "import os\nimport subprocess\nimport subprocess as sp\n\n\n"
        "def effect(command, use_shell):\n    from os import popen\n\n"
        f"    {body}\n"
    )
    found = [v for v in lint_file(source) if v.code == SHELL_CODE]
    assert [(v.row, v.value) for v in found] == [(9, value)]


@pytest.mark.parametrize(
    "body",
    [
        "subprocess.run(['ls', '--', command])",
        "subprocess.run(['ls', command], shell=False)",
        "subprocess.run(['git', '-c', 'core.fsmonitor=false', command])",
    ],
)
def test_lint_accepts_argument_lists(tmp_path: Path, body: str) -> None:
    source = tmp_path / "effects.py"
    source.write_text(f"import subprocess\n\n\ndef effect(command):\n    {body}\n")
    assert [v for v in lint_file(source) if v.code == SHELL_CODE] == []
