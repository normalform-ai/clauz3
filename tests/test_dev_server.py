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
