"""Refuse proofs after a native change to a protected path.

A workspace-edit session lets the agent edit project files with its own editor.
The runtime's deny rules should keep that editor away from the paths Clauz3,
git, CI and agent runtimes treat as trusted. This module is the backstop that
does not rely on those rules: the launcher snapshots the protected paths before
the agent starts, and the bridge compares the workspace against that snapshot
before every proof and again before every approval request.

The snapshot covers (``PROTECTED_DIRS`` and ``PROTECTED_FILES`` are the
single list; ``docs/reference/cli.md#workspace-edit`` explains each row):

* whole folders in ``PROTECTED_DIRS`` and single files in ``PROTECTED_FILES``,
  plus git's ``core.hooksPath`` folder and configuration files inside the
  project, and the operator's ``--policy`` and ``--skills-dir`` paths;
* everything the project root offers as an import: every top-level module
  file, every top-level folder's ``__init__`` file and bytecode cache, the
  top-level ``__pycache__`` and every top-level symlink;
* whatever a symlink under those points to, keyed by the path through it;
* every symlink in the project: a new or changed one that resolves outside
  the project lets an editor write outside it.

Top-level names match case-insensitively, as they do on macOS.

Changes made by approved Clauz3 effects count too. The baseline is fixed for
the session; restart the session to accept them.
"""

import hashlib
import importlib.abc
import importlib.machinery
import json
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

#: The run worker reads its project's snapshot from this file, if set.
SNAPSHOT_ENV = "CLAUZ3_PROTECTED_SNAPSHOT"

#: Folders protected with everything below them, relative to the project.
PROTECTED_DIRS = (
    ".clauz3",
    "cz3tools",
    "tools",
    ".agents",
    ".agent",
    ".claude",
    ".codex",
    ".pi",
    ".gemini",
    ".cursor",
    ".vscode",
    ".devcontainer",
    ".github",
    ".git/hooks",
    ".git/info",
)

#: Single protected files, relative to the project. A ``.git`` file (a
#: worktree's pointer to its git folder) is protected too.
PROTECTED_FILES = (
    ".git/config",
    ".git/config.worktree",
    "AGENTS.md",
    "GEMINI.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    ".mcp.json",
    "Justfile",
    ".justfile",
    "Makefile",
    "GNUmakefile",
    ".gitlab-ci.yml",
    ".gitmodules",
    "pyproject.toml",
    "uv.lock",
    "uv.toml",
    "conftest.py",
    "package.json",
    "Dockerfile",
    "Taskfile.yml",
    "Taskfile.yaml",
    "Taskfile.dist.yml",
    "Containerfile",
    "compose.yaml",
    "docker-compose.yml",
    "mise.toml",
    ".tool-versions",
    ".npmrc",
    "Rakefile",
    "Cargo.toml",
    "build.rs",
    ".mise.toml",
    ".envrc",
    ".pre-commit-config.yaml",
    "setup.py",
    "setup.cfg",
    "tox.ini",
    "noxfile.py",
)

#: Agent instruction files, protected wherever they are: runtimes load nested
#: ones (src/CLAUDE.md) when they work in that folder.
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md")

#: Suffixes Python imports a top-level module from.
MODULE_SUFFIXES = (".py", ".pyc", ".pyw", ".so", ".pyd")


@dataclass(frozen=True)
class Snapshot:
    """Fingerprints of the protected paths and of every symlink in a project.

    ``entries`` maps a project-relative path to its fingerprint: ``"dir"``,
    ``"link:<target>"`` or ``"file:<mode>:<sha256>"``. ``links`` maps each
    symlink anywhere in the project to its target.
    """

    project: Path
    extra: tuple[str, ...]
    entries: dict[str, str]
    links: dict[str, str]

    def to_json(self) -> str:
        return json.dumps(
            {
                "project": str(self.project),
                "extra": list(self.extra),
                "entries": self.entries,
                "links": self.links,
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> "Snapshot":
        data = json.loads(text)
        return cls(
            Path(data["project"]),
            tuple(data["extra"]),
            dict(data["entries"]),
            dict(data["links"]),
        )


class ProtectedPathsChanged(Exception):
    """A protected path changed natively since the session started."""

    def __init__(self, changes: list[str]) -> None:
        self.changes = changes
        shown = changes[:10]
        more = len(changes) - len(shown)
        listing = "\n".join(f"  {change}" for change in shown)
        if more:
            listing += f"\n  ... and {more} more"
        super().__init__(
            "Refused: protected paths changed since this session started:\n"
            f"{listing}\n"
            "Native edits may not touch Clauz3's configuration, the trusted "
            "layers, git metadata, agent configuration, build or CI files, "
            "top-level importable modules, or anything outside the project "
            "(including through symlinks). Clauz3 will not prove or request "
            "approval against changed trusted inputs. Ask the user to review "
            "or revert the change and start a new session. See "
            "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit"
        )


def relative_extras(project: Path, paths: Iterable[Path]) -> tuple[str, ...]:
    """Project-relative forms of the given paths that lie inside the project.

    Paths are resolved first, so a symlink into the project counts.

    >>> relative_extras(Path("/p"), [Path("/p/policy.yaml"), Path("/elsewhere")])
    ('policy.yaml',)
    """
    project = project.resolve()
    result = []
    for path in paths:
        path = path.resolve()
        if path.is_relative_to(project):
            result.append(path.relative_to(project).as_posix())
    return tuple(dict.fromkeys(result))


def editor_rules(
    project: Path, extra: Iterable[str] = (), snapshot: Snapshot | None = None
) -> dict[str, list[str]]:
    """What a Clauz3-owned editor must refuse to write, for the Pi editor.

    At least as strict as ``snapshot`` (taken now if not given): everything
    it fingerprints that no folder rule already covers (the real locations
    behind symlinks, case variants, top-level modules), plus all of
    ``.git``. Extra and git paths are folder rules even when absent, so a
    ``core.hooksPath`` folder that does not exist yet cannot be created.
    Folders cover everything below them; files match exactly;
    ``moduleSuffixes`` apply at the top level; every top-level folder's
    ``__init__`` file and ``__pycache__``, and ``instructionFiles`` at any
    depth, are refused too. All matching ignores case.

    >>> rules = editor_rules(Path("/nonexistent"), ["policy.yaml"])
    >>> ".git" in rules["dirs"], "policy.yaml" in rules["dirs"]
    (True, True)
    """
    extra = tuple(extra)
    dirs = [".git", *PROTECTED_DIRS, *extra, *git_paths(project)]
    files = [*PROTECTED_FILES]
    if snapshot is None and project.is_dir():
        snapshot = take_snapshot(project, extra)
    folders = {folder.casefold() for folder in dirs}

    def covered(path: str) -> bool:
        parts = path.casefold().split("/")
        return any("/".join(parts[:n]) in folders for n in range(1, len(parts) + 1))

    snapshot_keys = list(snapshot.entries) if snapshot else []
    for path, fingerprint in (snapshot.entries if snapshot else {}).items():
        if not covered(path):
            (dirs if fingerprint == "dir" else files).append(path)
        if fingerprint.startswith("link:"):
            # What a protected link points to inside the project: editing it
            # changes what imports through the link load. A folder counts
            # only where the snapshot followed the link (as it does under
            # protected paths and for packages), so the editor matches it;
            # a file or a missing target (it could be created) always counts.
            target = (project / path).resolve()
            followed = any(key.startswith(f"{path}/") for key in snapshot_keys)
            if target.is_relative_to(project.resolve()) and (
                not target.is_dir() or followed
            ):
                relative = target.relative_to(project.resolve()).as_posix()
                if not covered(relative):
                    (dirs if target.is_dir() else files).append(relative)
    return {
        "dirs": list(dict.fromkeys(dirs)),
        "files": list(dict.fromkeys(files)),
        "moduleSuffixes": list(MODULE_SUFFIXES),
        "instructionFiles": list(INSTRUCTION_FILES),
    }


def take_snapshot(project: Path, extra: Iterable[str] = ()) -> Snapshot:
    """Fingerprint the protected paths of ``project`` (an absolute, real path).

    A symlink under a protected path is followed wherever it points, and
    what it reaches is keyed by the path through the link, which is the path
    an import or an editor uses (``cz3tools -> /shared/layers`` protects
    ``cz3tools/email/trusted/effects.py``). A target inside the project is
    also keyed by its real path. A top-level symlink outside the protected
    names is followed when it points at a package or a file; ``.git`` is
    never followed (its config, hooks and info are walked through it).
    """
    extra = tuple(extra)
    entries: dict[str, str] = {}
    roots, protected_heads = _protected_roots(project, extra)
    seen: set[Path] = set()

    def visit(path: Path, key: str, follow: bool) -> None:
        for item in _walk(path):
            sub = item.relative_to(path).as_posix()
            relative = key if sub == "." else f"{key}/{sub}"
            if relative in entries:
                continue
            entries[relative] = _fingerprint(item)
            if not item.is_symlink() or not follow:
                continue
            target = item.resolve()
            if target.is_file() and target.is_relative_to(project):
                # A linked file inside the project is keyed by its real path
                # too, which is the path an import reports.
                entries.setdefault(
                    target.relative_to(project).as_posix(), _fingerprint(target)
                )
            if target in seen or not target.is_dir():
                continue
            seen.add(target)
            visit(target, relative, follow)
            if target.is_relative_to(project):
                visit(target, target.relative_to(project).as_posix(), follow)

    for relative in roots:
        path = project / relative
        top = relative.split("/", 1)[0]
        if top.casefold() in protected_heads or "/" in relative:
            visit(path, relative, follow=top != ".git" or "/" in relative)
        elif path.is_symlink() and top != ".git":
            # A generic top-level link: a package or module it points at is
            # importable under its name.
            target = path.resolve()
            package = target.is_dir() and any(
                child.name.split(".", 1)[0] == "__init__" for child in _listing(target)
            )
            visit(path, relative, follow=package or target.is_file())
        else:
            visit(path, relative, follow=False)
    links: dict[str, str] = {}
    for path in _scan(project):
        relative = path.relative_to(project).as_posix()
        if path.is_symlink():
            links[relative] = os.readlink(path)
        if not path.is_symlink() or path.name.casefold() in {
            name.casefold() for name in INSTRUCTION_FILES
        }:
            # Instruction files count by content, through a link as well.
            entries.setdefault(relative, _fingerprint(path))
    return Snapshot(project, extra, entries, links)


def changes(before: Snapshot) -> list[str]:
    """Describe how the workspace's protected paths differ from ``before``.

    An empty list means nothing protected changed.
    """
    project = before.project
    after = take_snapshot(project, before.extra)
    found = []
    for path in sorted(before.entries.keys() | after.entries.keys()):
        old, new = before.entries.get(path), after.entries.get(path)
        if old == new:
            continue
        if old is None:
            found.append(f"added: {path}")
        elif new is None:
            found.append(f"removed: {path}")
        else:
            found.append(f"changed: {path}")
    for path, target in sorted(after.links.items()):
        if before.links.get(path) == target:
            continue
        resolved = (project / path).resolve()
        if not resolved.is_relative_to(project):
            found.append(f"symlink out of the project: {path} -> {target}")
    return found


def protected_findings(before: Snapshot, modules: Iterable[str]) -> list[str]:
    """:func:`changes`, plus imported project files the snapshot does not cover.

    ``modules`` are the project-relative real paths of the files a run has
    imported. Trusted code may import project modules, and the agent can edit
    any that is not protected, so such an import is refused.

    >>> before = Snapshot(Path("/nonexistent"), (), {"cz3tools/x.py": "f"}, {})
    >>> protected_findings(before, ["cz3tools/x.py", "myapp/db.py"])
    ['removed: cz3tools/x.py', 'imported from an unprotected path: myapp/db.py']
    """
    found = changes(before)
    found += [
        f"imported from an unprotected path: {module}"
        for module in modules
        if module not in before.entries
    ]
    return found


class ImportGuard(importlib.abc.MetaPathFinder):
    """Refuse to import a project file the snapshot does not protect as it was.

    Installed first on ``sys.meta_path`` in the run worker, before the proof
    imports anything. For every import it asks the finders after it where
    the module would come from; a file inside the project must be in the
    snapshot with the same fingerprint, or the import is refused before any
    of its code runs: an unprotected file, and a protected one edited since
    the session started, alike. It only looks; the regular finders load what
    it allows.
    """

    def __init__(self, before: Snapshot) -> None:
        self.project = os.path.realpath(before.project)
        self.entries = dict(before.entries)

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None:
                if spec.has_location and spec.origin:
                    self.check(fullname, spec.origin)
                break
        return None

    def check(self, fullname: str, origin: str) -> None:
        """Raise if ``origin`` is an unprotected or changed project file.

        The path the import used is checked first (it may run through a
        symlink under a protected folder), then the file's real path.
        """
        keys = []
        for candidate in (os.path.normpath(origin), os.path.realpath(origin)):
            if os.path.commonpath([self.project, candidate]) == self.project:
                keys.append(
                    (
                        Path(os.path.relpath(candidate, self.project)).as_posix(),
                        candidate,
                    )
                )
        if not keys:
            return
        relative = keys[0][0]
        known = [(key, path) for key, path in keys if key in self.entries]
        if not known:
            raise ImportError(
                f"refused to import {fullname} from {relative}: the agent may "
                "edit it in this workspace-edit session. Move trusted "
                "dependencies under cz3tools/ or install them as a library.",
                name=fullname,
            )
        if not any(
            _fingerprint(Path(path)) == self.entries[key] for key, path in known
        ):
            raise ImportError(
                f"refused to import {fullname} from {relative}: it changed since "
                "this workspace-edit session started.",
                name=fullname,
            )


def environment_problem(project: Path) -> str:
    """Why this interpreter cannot back a workspace-edit session, or ``""``.

    Its environment and import path must lie outside the project: code the
    agent may edit would otherwise run before any check (a ``.pth`` file, a
    patched clauz3).

    >>> environment_problem(Path("/nonexistent-project"))
    ''
    """
    project = project.resolve()
    candidates = [sys.prefix, sys.base_prefix, sys.executable, *sys.path]
    for candidate in candidates:
        if not candidate:
            continue
        real = Path(candidate).resolve()
        if real.is_relative_to(project):
            return (
                f"{real} is inside the project, so the agent could edit code this "
                "process runs. Install clauz3 in an environment outside the "
                "project (for example `uv tool install clauz3`) and unset "
                "PYTHONPATH."
            )
    return ""


def check(before: Snapshot) -> None:
    """Raise :class:`ProtectedPathsChanged` if a protected path changed."""
    if found := changes(before):
        raise ProtectedPathsChanged(found)


def _protected_roots(
    project: Path, extra: tuple[str, ...]
) -> tuple[list[str], set[str]]:
    """Project-relative paths whose whole subtree is fingerprinted, and the
    case-folded top-level names that are protected as such.

    A top-level name matches every entry that equals it in any case, so a
    ``makefile`` beside ``Makefile`` is protected too.
    """
    names: list[str] = [*PROTECTED_DIRS, *PROTECTED_FILES, *extra]
    names += git_paths(project)
    heads = {name.split("/", 1)[0].casefold() for name in names}
    listing = _listing(project)
    by_case: dict[str, list[str]] = {}
    for entry in listing:
        by_case.setdefault(entry.name.casefold(), []).append(entry.name)
    roots: list[str] = []
    for name in names:
        head, _, rest = name.partition("/")
        for actual in by_case.get(head.casefold(), [head]):
            roots.append(f"{actual}/{rest}" if rest else actual)
    for entry in listing:
        name = entry.name
        if name == ".git" and not entry.is_symlink() and entry.is_dir():
            continue  # Only its config, hooks and info carry authority.
        if entry.is_symlink() or name == ".git":
            # Fingerprinted by target; a target inside the project is walked.
            roots.append(name)
        elif entry.is_file() and name.casefold().endswith(MODULE_SUFFIXES):
            roots.append(name)
        elif name == "__pycache__":
            # Bytecode for top-level modules; an unchecked .pyc loads without
            # its source being consulted.
            roots.append(name)
        elif entry.is_dir():
            initializers = [
                f"{name}/{child.name}"
                for child in _listing(entry)
                if child.name.split(".", 1)[0] == "__init__"
            ]
            roots.extend(initializers)
            if initializers:
                # A package's bytecode cache holds its initializer's .pyc.
                roots.append(f"{name}/__pycache__")
    return list(dict.fromkeys(roots)), heads


def _listing(folder: Path) -> list[Path]:
    if folder.is_symlink() or not folder.is_dir():
        return []
    return sorted(folder.iterdir())


def _walk(path: Path) -> Iterator[Path]:
    """The path and, for a real folder, everything below it; links not followed."""
    if not path.is_symlink() and not path.exists():
        return
    yield path
    if path.is_symlink() or not path.is_dir():
        return
    for folder, dirs, files in os.walk(path, followlinks=False):
        dirs.sort()
        for name in [*dirs, *sorted(files)]:
            yield Path(folder) / name


def _fingerprint(path: Path) -> str:
    """``dir``, ``link:<target>`` or ``file:<mode>:<sha256>`` for ``path``."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        # A link to a file stands for that file's content too.
        target = path.resolve()
        content = _fingerprint(target) if target.is_file() else ""
        return f"link:{os.readlink(path)}" + (f":{content}" if content else "")
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    digest = hashlib.sha256()
    if stat.S_ISREG(info.st_mode):
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
    return f"file:{stat.S_IMODE(info.st_mode):o}:{digest.hexdigest()}"


def _scan(project: Path) -> Iterator[Path]:
    """Every symlink in the project, and every nested instruction file."""
    names = {name.casefold() for name in INSTRUCTION_FILES}
    git_objects = project / ".git" / "objects"
    for folder, dirs, files in os.walk(project, followlinks=False):
        here = Path(folder)
        for name in [*dirs, *files]:
            path = here / name
            if path.is_symlink() or (name in files and name.casefold() in names):
                yield path
        if here == git_objects:
            # Content-addressed and often huge: links at its top level are
            # checked, its fan-out folders are not walked.
            dirs[:] = []


def git_paths(project: Path) -> list[str]:
    """In-project paths git reads with authority beyond the static rows.

    The ``core.hooksPath`` folder and every configuration file git loads
    (``[include]`` targets), relative to the project. A git error fails
    closed: nothing would say which files git trusts.
    """
    paths = [hooks] if (hooks := hooks_path(project)) is not None else []
    if not (project / ".git").exists():
        return paths
    git = _git_executable()
    output = _git(git, project, "config", "--list", "--show-origin", "--includes", "-z")
    # With -z: origin NUL key LF value NUL, repeated.
    fields = (output or "").split("\0")
    for origin in fields[0::2]:
        if origin.startswith("file:"):
            path = (project / origin.removeprefix("file:")).resolve()
            if path.is_relative_to(project):
                paths.append(path.relative_to(project).as_posix())
    return list(dict.fromkeys(paths))


def hooks_path(project: Path) -> str | None:
    """A ``core.hooksPath`` folder inside the project, relative to it."""
    if not (project / ".git").exists():
        return None
    git = _git_executable()
    value = (_git(git, project, "config", "--get", "core.hooksPath") or "").strip()
    if not value:
        return None
    hooks = (project / Path(value).expanduser()).resolve()
    if not hooks.is_relative_to(project):
        return None
    # A hooks path at the project root protects the whole project.
    return hooks.relative_to(project).as_posix()


def _git_executable() -> str:
    """git, which a project with a ``.git`` needs to say which files it trusts."""
    git = shutil.which("git")
    if git is None:
        raise ValueError(
            "workspace edit needs git to read this project's git configuration "
            "(hooks path, included files); install git or remove .git"
        )
    return git


def _git(git: str, project: Path, *args: str) -> str | None:
    """Run git config: its output, None when unset (exit 1), else an error."""
    result = subprocess.run(
        [git, "-C", str(project), *args], capture_output=True, text=True, check=False
    )
    if result.returncode == 1:
        return None
    if result.returncode:
        raise ValueError(
            "cannot read the project's git configuration for workspace edit: "
            + result.stderr.strip()
        )
    return result.stdout
