"""The refusal paths of ``just stable`` and ``just try`` (scripts/dev-server.sh).

Each case stops before anything is pulled, installed or served.
"""

import os
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "dev-server.sh"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "clauz3"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("x\n")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "init")
    return path


@pytest.fixture
def busy_port() -> Iterator[int]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


def _stable(repo: Path, port: int, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "CLAUZ3_STABLE_REPO": str(repo),
        "CLAUZ3_STABLE_DIR": str(tmp_path),
        "CLAUZ3_STABLE_PORT": str(port),
        # A uv on PATH must never be reached by these refusal cases.
        "PATH": f"{tmp_path / 'no-bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
    }
    return subprocess.run(
        [str(SCRIPT), "stable", ""], env=env, capture_output=True, text=True
    )


def test_stable_refuses_a_branch_other_than_main(repo: Path, tmp_path: Path) -> None:
    _git(repo, "switch", "-q", "-c", "feature")
    result = _stable(repo, 1, tmp_path)
    assert result.returncode == 1
    assert "is on 'feature', not main" in result.stderr


def test_stable_refuses_uncommitted_changes(repo: Path, tmp_path: Path) -> None:
    (repo / "README.md").write_text("changed\n")
    result = _stable(repo, 1, tmp_path)
    assert result.returncode == 1
    assert "uncommitted changes" in result.stderr
    assert "README.md" in result.stderr


def test_stable_reports_a_busy_port_without_stopping_it(
    repo: Path, tmp_path: Path, busy_port: int
) -> None:
    result = _stable(repo, busy_port, tmp_path)
    assert result.returncode == 1
    assert f"Port {busy_port} is already in use" in result.stderr
    assert "Stop it with Ctrl-C" in result.stderr or "Stop the server" in result.stderr
    # The listener is still ours and still accepting.
    with socket.create_connection(("127.0.0.1", busy_port), timeout=1):
        pass


def test_try_needs_a_target() -> None:
    result = subprocess.run([str(SCRIPT), "try", ""], capture_output=True, text=True)
    assert result.returncode != 0
    assert "usage: just try" in result.stderr


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    """``uv``, ``uvx`` and ``gh`` that print their arguments instead of running."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ["uv", "uvx"]:
        (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*"\necho "cwd $PWD"\n')
    (bin_dir / "gh").write_text('#!/bin/sh\necho "gh-$*" >&2\necho abc123sha\n')
    for path in bin_dir.iterdir():
        path.chmod(0o755)
    return bin_dir


def _try(stubs: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **{k: v for k, v in os.environ.items() if k != "CLAUZ3_TRY_PORT"},
        "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
        "CLAUZ3_INVOCATION_DIR": str(cwd),
        # Temporary project folders land here, not in the real TMPDIR.
        "TMPDIR": str(cwd),
    }
    return subprocess.run(
        [str(SCRIPT), "try", *args], env=env, capture_output=True, text=True
    )


def test_try_runs_a_relative_worktree_path_from_the_invocation_dir(
    stubs: Path, tmp_path: Path
) -> None:
    (tmp_path / "work" / "feature").mkdir(parents=True)
    result = _try(stubs, tmp_path / "work", "feature", "scratch")
    assert result.returncode == 0, result.stderr
    project = (tmp_path / "work" / "feature").resolve()
    scratch = (tmp_path / "work" / "scratch").resolve()
    assert f"uv run --project {project} clauz3 ui --port " in result.stdout
    assert f"cwd {scratch}" in result.stdout


def test_try_resolves_a_pr_number_before_any_same_named_folder(
    stubs: Path, tmp_path: Path
) -> None:
    (tmp_path / "64").mkdir()
    result = _try(stubs, tmp_path, "64")
    assert result.returncode == 0, result.stderr
    assert "gh-pr view 64 --repo normalform-ai/clauz3" in result.stderr
    assert (
        "uvx --from git+https://github.com/normalform-ai/clauz3@abc123sha clauz3 ui"
        in result.stdout
    )


def test_try_runs_a_ref_in_a_temporary_folder(stubs: Path, tmp_path: Path) -> None:
    result = _try(stubs, tmp_path, "cmungall/some-branch")
    assert result.returncode == 0, result.stderr
    assert "clauz3@cmungall/some-branch clauz3 ui --port 87" in result.stdout
    assert "clauz3-try." in result.stdout


def test_stable_refuses_a_missing_project_folder(repo: Path, tmp_path: Path) -> None:
    env = {
        **os.environ,
        "CLAUZ3_STABLE_REPO": str(repo),
        "CLAUZ3_STABLE_DIR": str(tmp_path / "missing"),
        "CLAUZ3_STABLE_PORT": "1",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    }
    result = subprocess.run(
        [str(SCRIPT), "stable", ""], env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "set CLAUZ3_STABLE_DIR" in result.stderr


def test_only_the_two_commands_are_dispatched() -> None:
    result = subprocess.run(
        [str(SCRIPT), "port_in_use", "1"], capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "usage:" in result.stderr


def test_stable_pulls_reinstalls_and_serves(
    repo: Path, tmp_path: Path, stubs: Path
) -> None:
    """The happy path, with uv and clauz3 stubbed to print their arguments."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "-u", "origin", "main")
    (stubs / "clauz3").write_text(
        '#!/bin/sh\necho "clauz3 $*"\necho "cwd $PWD"\necho "bridges=$CLAUZ3_BRIDGES"\n'
    )
    (stubs / "clauz3").chmod(0o755)
    slack = tmp_path / "slack"
    slack.mkdir()
    project = tmp_path / "stuff"
    project.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {
        **os.environ,
        "CLAUZ3_STABLE_REPO": str(repo),
        "CLAUZ3_STABLE_DIR": str(project),
        "CLAUZ3_STABLE_PORT": str(port),
        "CLAUZ3_STABLE_SLACK_REPO": str(slack),
        "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
    }
    result = subprocess.run(
        [str(SCRIPT), "stable", "slack,terminal"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (
        f"uv tool install --no-sources --editable {repo} "
        f"--with-editable {slack} --reinstall"
    ) in result.stdout
    assert f"clauz3 ui --port {port}" in result.stdout
    assert f"cwd {project.resolve()}" in result.stdout
    assert "bridges=slack,terminal" in result.stdout
    # Without the Slack repository, it is left out.
    env["CLAUZ3_STABLE_SLACK_REPO"] = str(tmp_path / "missing")
    result = subprocess.run(
        [str(SCRIPT), "stable", ""], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "--with-editable" not in result.stdout
    assert "bridges=\n" in result.stdout
