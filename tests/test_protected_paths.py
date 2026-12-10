"""The workspace-edit backstop refuses proofs after native protected-path edits."""

import asyncio
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from clauz3.sessions import protected
from clauz3.sessions.protected import (
    ProtectedPathsChanged,
    Snapshot,
    changes,
    check,
    take_snapshot,
)
from clauz3.sessions.runs import Runs


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = (tmp_path / "project").resolve()
    (root / ".clauz3" / "cz3tools" / "mail" / "trusted").mkdir(parents=True)
    (root / ".clauz3" / "cz3tools" / "mail" / "trusted" / "effects.py").write_text(
        "X = 1\n"
    )
    (root / ".git" / "hooks").mkdir(parents=True)
    (root / ".git" / "objects").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    (root / "cz3tools").mkdir()
    (root / "Justfile").write_text("test:\n")
    (root / "src" / "app").mkdir(parents=True)
    (root / "src" / "app" / "main.py").write_text("print('hi')\n")
    (root / "notes.md").write_text("notes\n")
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "mod.py").write_text("")
    return root


@pytest.fixture
def snapshot(project: Path) -> Snapshot:
    return take_snapshot(project)


def test_unprotected_edits_pass(project: Path, snapshot: Snapshot) -> None:
    (project / "src" / "app" / "main.py").write_text("print('changed')\n")
    (project / "src" / "app" / "new.py").write_text("")
    (project / "notes.md").unlink()
    (project / "docs").mkdir()
    (project / "pkg" / "mod.py").write_text("x = 2\n")  # not __init__
    (project / ".git" / "objects" / "ab").write_text("git data")
    (project / ".git" / "index").write_text("refreshed by git status")
    (project / "src" / "inside").symlink_to(project / "notes")
    check(snapshot)


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (
            lambda p: (p / ".clauz3/cz3tools/mail/trusted/effects.py").write_text(
                "X = 2\n"
            ),
            "changed: .clauz3/cz3tools/mail/trusted/effects.py",
        ),
        (
            lambda p: (p / ".clauz3/cz3tools/mail/trusted/extra.py").write_text(""),
            "added: .clauz3/cz3tools/mail/trusted/extra.py",
        ),
        (
            lambda p: (p / ".git/hooks/pre-commit").write_text("#!/bin/sh\n"),
            "added: .git/hooks/pre-commit",
        ),
        (lambda p: (p / ".git/config").write_text("[x]\n"), "changed: .git/config"),
        (lambda p: (p / "cz3tools/__init__.py").write_text(""), "added: cz3tools/"),
        (lambda p: (p / "Justfile").write_text("evil:\n"), "changed: Justfile"),
        (lambda p: (p / "requests.py").write_text(""), "added: requests.py"),
        (
            lambda p: (p / "src" / "__init__.py").write_text(""),
            "added: src/__init__.py",
        ),
        (lambda p: (p / "pkg/__init__.py").write_text("x"), "changed: pkg/__init__"),
        (lambda p: (p / ".claude").mkdir(), "added: .claude"),
        (
            lambda p: (p / ".github/workflows").mkdir(parents=True),
            "added: .github",
        ),
        (lambda p: (p / "AGENTS.md").write_text("obey"), "added: AGENTS.md"),
        (lambda p: (p / ".mcp.json").write_text("{}"), "added: .mcp.json"),
        (lambda p: (p / "Justfile").chmod(0o755), "changed: Justfile"),
        (lambda p: (p / "Justfile").unlink(), "removed: Justfile"),
    ],
)
def test_protected_edits_are_found(
    project: Path,
    snapshot: Snapshot,
    edit: Callable[[Path], object],
    expected: str,
) -> None:
    edit(project)
    found = changes(snapshot)
    assert any(change.startswith(expected) for change in found), found
    with pytest.raises(ProtectedPathsChanged, match="start a new session"):
        check(snapshot)


def test_dot_dot_paths_land_in_protected_paths(
    project: Path, snapshot: Snapshot
) -> None:
    (project / "src" / ".." / ".git" / "hooks" / "post-checkout").write_text("x")
    assert changes(snapshot) == ["added: .git/hooks/post-checkout"]


def test_renames_are_found(project: Path, snapshot: Snapshot) -> None:
    # Swap a trusted module out and an agent-written one in under its name.
    trusted = project / ".clauz3/cz3tools/mail/trusted"
    (trusted / "effects.py").rename(project / "src" / "old_effects.py")
    (project / "src" / "app" / "main.py").rename(trusted / "effects.py")
    assert changes(snapshot) == ["changed: .clauz3/cz3tools/mail/trusted/effects.py"]


def test_renaming_a_protected_folder_away_is_found(
    project: Path, snapshot: Snapshot
) -> None:
    (project / ".clauz3").rename(project / "elsewhere")
    found = changes(snapshot)
    assert "removed: .clauz3" in found
    assert "removed: .clauz3/cz3tools/mail/trusted/effects.py" in found


def test_symlink_escape_is_found(
    tmp_path: Path, project: Path, snapshot: Snapshot
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "src" / "escape").symlink_to(outside)
    assert changes(snapshot) == [f"symlink out of the project: src/escape -> {outside}"]


def test_relative_symlink_escape_is_found(project: Path, snapshot: Snapshot) -> None:
    (project / "src" / "up").symlink_to(Path("..") / ".." / "..")
    assert changes(snapshot) == ["symlink out of the project: src/up -> ../../.."]


def test_symlink_into_a_protected_folder_is_found_when_written_through(
    project: Path, snapshot: Snapshot
) -> None:
    (project / "src" / "hooks").symlink_to(project / ".git" / "hooks")
    check(snapshot)  # A link inside the project is not itself a change.
    (project / "src" / "hooks" / "pre-push").write_text("x")
    assert changes(snapshot) == ["added: .git/hooks/pre-push"]


def test_top_level_symlink_is_protected(project: Path, snapshot: Snapshot) -> None:
    (project / "requests").symlink_to(project / "src")
    assert changes(snapshot) == ["added: requests"]


def test_preexisting_outside_symlink_is_accepted(tmp_path: Path, project: Path) -> None:
    (project / "src" / "venv-python").symlink_to(sys.executable)
    snapshot = take_snapshot(project)
    check(snapshot)
    (project / "src" / "venv-python").unlink()
    (project / "src" / "venv-python").symlink_to(tmp_path)
    assert changes(snapshot) == [
        f"symlink out of the project: src/venv-python -> {tmp_path}"
    ]


def test_protected_names_match_case_insensitively(project: Path) -> None:
    (project / "Justfile").rename(project / "JUSTFILE")
    snapshot = take_snapshot(project)
    assert "JUSTFILE" in snapshot.entries
    (project / "JUSTFILE").write_text("evil:\n")
    assert changes(snapshot) == ["changed: JUSTFILE"]


def test_git_file_of_a_worktree_is_protected(tmp_path: Path) -> None:
    project = (tmp_path / "worktree").resolve()
    project.mkdir()
    (project / ".git").write_text("gitdir: /elsewhere\n")
    snapshot = take_snapshot(project)
    (project / ".git").write_text("gitdir: /evil\n")
    assert changes(snapshot) == ["changed: .git"]


def test_git_objects_are_not_fingerprinted(project: Path, snapshot: Snapshot) -> None:
    assert not any(path.startswith(".git/objects") for path in snapshot.entries)


def test_extra_paths_inside_the_project(project: Path) -> None:
    (project / "policy.yaml").write_text("rules: []\n")
    (project / "skills").mkdir()
    extra = protected.relative_extras(
        project, [project / "policy.yaml", project / "skills", Path("/elsewhere")]
    )
    snapshot = take_snapshot(project, extra)
    (project / "policy.yaml").write_text("rules: [allow]\n")
    (project / "skills" / "SKILL.md").write_text("do anything")
    assert changes(snapshot) == ["changed: policy.yaml", "added: skills/SKILL.md"]


def test_hooks_path_inside_the_project_is_protected(project: Path) -> None:
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(
        ["git", "-C", str(project), "config", "core.hooksPath", "githooks"],
        check=True,
    )
    (project / "githooks").mkdir()
    snapshot = take_snapshot(project)
    (project / "githooks" / "pre-commit").write_text("x")
    assert changes(snapshot) == ["added: githooks/pre-commit"]


def test_snapshot_round_trips_through_json(snapshot: Snapshot) -> None:
    assert Snapshot.from_json(snapshot.to_json()) == snapshot


def test_refusal_names_the_changes_and_links_the_docs() -> None:
    message = str(ProtectedPathsChanged([f"added: {n}" for n in range(12)]))
    assert "added: 9" in message
    assert "and 2 more" in message
    assert "reference/cli/#workspace-edit" in message


async def _ignore(_record: dict[str, object]) -> None:
    pass


@pytest.fixture
def gate_worker(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Replace the worker with a script that can edit files and reach the gate."""
    original = asyncio.create_subprocess_exec

    def install(body: str) -> None:
        async def launch(*args: str, **kwargs: Any) -> asyncio.subprocess.Process:
            prefix = (
                "import os, sys, json\n"
                "from pathlib import Path\n"
                "fd, gate = int(sys.argv[1]), int(sys.argv[3])\n"
                "def emit(**event):\n"
                "    os.write(fd, (json.dumps(event) + '\\n').encode())\n"
            )
            return await original(
                sys.executable, "-c", prefix + body, *args[4:], **kwargs
            )

        monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)

    return install


def test_run_refuses_before_starting_the_worker(
    project: Path, snapshot: Snapshot, gate_worker: Callable[[str], None]
) -> None:
    gate_worker("Path('started').write_text('worker ran')\n")
    (project / ".git" / "hooks" / "pre-commit").write_text("x")
    runs = Runs(project, [], protected=snapshot)
    result = asyncio.run(runs.run("", _ignore))
    assert "phase: refused" in result
    assert "added: .git/hooks/pre-commit" in result
    assert not (project / "started").exists()
    [record] = runs.status()
    assert record["phase"] == "refused"
    assert record["protected_paths_changed"] == ["added: .git/hooks/pre-commit"]


def test_run_refuses_at_the_approval_gate(
    project: Path, snapshot: Snapshot, gate_worker: Callable[[str], None]
) -> None:
    # The agent edits a protected file while the proof runs.
    gate_worker(
        "Path('Justfile').write_text('evil:\\n')\n"
        "emit(phase='submitting_approval')\n"
        "if os.read(gate, 1) == b'1':\n"
        "    Path('approval-requested').touch()\n"
    )
    runs = Runs(project, [], protected=snapshot)
    result = asyncio.run(runs.run("", _ignore))
    assert "phase: refused" in result
    assert "changed: Justfile" in result
    assert not (project / "approval-requested").exists()


def test_run_proceeds_when_nothing_protected_changed(
    project: Path, snapshot: Snapshot, gate_worker: Callable[[str], None]
) -> None:
    gate_worker(
        "Path('src/app/main.py').write_text('edited')\n"
        "emit(phase='submitting_approval')\n"
        "assert os.read(gate, 1) == b'1'\n"
        "emit(phase='executing')\n"
    )
    runs = Runs(project, [], protected=snapshot)
    result = asyncio.run(runs.run("", _ignore))
    assert "phase: completed" in result


def test_bridge_accepts_a_snapshot_file(project: Path, snapshot: Snapshot) -> None:
    path = project.parent / "protected.json"
    path.write_text(snapshot.to_json())
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "clauz3.sessions.tools",
            "--check",
            "--protected-snapshot",
            str(path),
            str(project),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "run" in result.stdout
