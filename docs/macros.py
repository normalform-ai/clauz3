"""Macros for inlining repo files into the mkdocs site.

Eight primitives, all callable from any .md page via ``{{ ... }}``:

- ``include_file(path)`` — inline one file in a fenced block.
- ``include_lines(path, prefix)`` — inline only the lines that start with
  ``prefix`` (ignoring indentation), such as a case's guarantee decorators.
  Unlike ``include_file`` it emits no path header.
- ``include_markdown(path)`` — inline a markdown file as rendered markdown
  (no fence). Use this to surface a tool's ``README.md`` on a doc page.
- ``list_dir(path, glob="**/*")`` — bulleted listing of matching files.
- ``include_dir(path, glob="**/*", sort="path", heading_level=4)`` — iterate
  and inline each matching file.
- ``case(example, name)`` — one proof case: its expected outcome, the reason,
  the program and, for a few cases, what ``clauz3 prove`` prints.
- ``all_cases(example)`` — every case of an example, in one section per
  expected outcome.
- ``checker_output(example, name)`` — only what ``clauz3 prove`` prints.

The last three read ``docs/includes/cases/<example>.yaml``, which gives the
expected outcome of every case and one sentence saying why. Checker output comes
from running the checker during the build, which fails if the outcome is not the
expected one. Only the cases listed under ``output`` run, because each proof
takes about a second.

Paths are resolved relative to the repo root (the directory containing
``mkdocs.yml``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import yaml

_EXTENSION_LANGUAGE = {
    ".py": "python",
    ".pyi": "python",
    ".md": "markdown",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".sh": "bash",
    ".bash": "bash",
    ".html": "html",
    ".css": "css",
    ".txt": "",
}

_FILENAME_LANGUAGE = {
    "Justfile": "just",
    "Makefile": "make",
    "Dockerfile": "dockerfile",
}

_SKIP_DIR_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _language_for(path: Path) -> str:
    if path.name in _FILENAME_LANGUAGE:
        return _FILENAME_LANGUAGE[path.name]
    return _EXTENSION_LANGUAGE.get(path.suffix, "")


def _should_skip(path: Path) -> bool:
    return any(part in _SKIP_DIR_PARTS for part in path.parts)


def _resolve(root: Path, raw: str) -> Path:
    candidate = (root / raw).resolve()
    if not candidate.exists():
        raise FileNotFoundError(f"macros: path does not exist: {raw!r}")
    return candidate


def _matching_files(directory: Path, glob: str) -> list[Path]:
    return sorted(
        p
        for p in directory.glob(glob)
        if p.is_file() and not _should_skip(p.relative_to(directory))
    )


def lines_starting_with(text: str, prefix: str) -> list[str]:
    r"""Return the lines of ``text`` whose stripped form starts with ``prefix``.

    >>> source = "import x\n@g(1)\n@g(2)\ndef main():\n    @g(3)\n"
    >>> lines_starting_with(source, "@g(")
    ['@g(1)', '@g(2)', '    @g(3)']
    """
    return [line for line in text.splitlines() if line.lstrip().startswith(prefix)]


class Outcome(NamedTuple):
    """How the docs present one expected outcome of ``clauz3 prove``."""

    title: str
    label: str
    admonition: str
    suffix: str
    exit_code: int
    printed: tuple[str, ...]


#: Expected outcomes, by the key that lists their cases in the YAML file.
OUTCOMES = {
    "proves": Outcome(
        "Cases that prove", "Expected: proves", "success", "_pass", 0, (": proved!",)
    ),
    "rejected": Outcome(
        "Cases that are rejected",
        "Expected: rejected",
        "failure",
        "_fail",
        1,
        # A guarantee can be refuted, or refused because it cannot be checked.
        (": failed ", ": partially proved "),
    ),
    "unsupported": Outcome(
        "Cases outside the supported subset",
        "Expected: not checked",
        "warning",
        "_skip",
        1,
        (": skipped ",),
    ),
}


class CaseCatalog(NamedTuple):
    """The proof cases of one example, read from its YAML file."""

    directory: Path
    cases: str
    prove: list[str]
    output: list[str]
    reasons: dict[str, dict[str, str]]

    def outcome_of(self, name: str) -> str:
        """The key in ``OUTCOMES`` that lists the case ``name``."""
        (key,) = [key for key, cases in self.reasons.items() if name in cases]
        return key

    def source(self, name: str) -> Path:
        return self.directory / self.cases / f"{name}.py"

    def command(self, name: str) -> list[str]:
        """Arguments of ``clauz3``, run from ``directory``, that prove ``name``."""
        return ["prove", *self.prove, f"{self.cases}/{name}.py"]


def load_catalog(root: Path, example: str) -> CaseCatalog:
    """Read ``docs/includes/cases/<example>.yaml`` under ``root``."""
    path = _resolve(root, f"docs/includes/cases/{example}.yaml")
    data = yaml.safe_load(path.read_text())
    return CaseCatalog(
        directory=_resolve(root, data["directory"]),
        cases=data["cases"],
        prove=data["prove"],
        output=data["output"],
        reasons={key: data[key] for key in OUTCOMES if key in data},
    )


def program_text(source: str) -> str:
    r"""``source`` without its lint directives.

    >>> program_text("# ruff: noqa: F821\nimport clauz3\n")
    'import clauz3'
    """
    lines = [x for x in source.splitlines() if not x.startswith("# ruff: noqa")]
    return "\n".join(lines).strip()


def run_checker(catalog: CaseCatalog, name: str) -> str:
    """Prove a case with the ``clauz3`` command line and return what it prints.

    Raises ``ValueError`` if the outcome is not the one the catalog expects.
    """
    command = catalog.command(name)
    completed = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "clauz3", *command],
        cwd=catalog.directory,
        capture_output=True,
        text=True,
        check=False,
    )
    expected = OUTCOMES[catalog.outcome_of(name)]
    if completed.returncode != expected.exit_code or not any(
        text in completed.stdout for text in expected.printed
    ):
        raise ValueError(
            f"macros: {name} should be {expected.label!r}, but clauz3 exited "
            f"{completed.returncode}: {completed.stdout}{completed.stderr}"
        )
    return f"$ clauz3 {' '.join(command)}\n{completed.stdout.rstrip()}"


def define_env(env):  # type: ignore[no-untyped-def]
    root = Path(env.project_dir).resolve()

    @env.macro  # type: ignore[misc]
    def include_file(path: str, language: str | None = None) -> str:
        target = _resolve(root, path)
        lang = language if language is not None else _language_for(target)
        body = target.read_text()
        rel = target.relative_to(root)
        fence = f"```{lang}" if lang else "```"
        return f"`{rel}`\n\n{fence}\n{body.rstrip()}\n```"

    @env.macro  # type: ignore[misc]
    def include_lines(path: str, prefix: str, language: str | None = None) -> str:
        """Inline the lines of ``path`` that start with ``prefix``, fenced."""
        target = _resolve(root, path)
        lines = lines_starting_with(target.read_text(), prefix)
        if not lines:
            raise ValueError(f"macros: no line in {path!r} starts with {prefix!r}")
        lang = language if language is not None else _language_for(target)
        body = "\n".join(lines)
        return f"```{lang}\n{body}\n```"

    @env.macro  # type: ignore[misc]
    def include_markdown(path: str) -> str:
        """Inline a markdown file as rendered markdown (no fence).

        Use this to surface a tool's existing ``README.md`` on a doc page
        instead of duplicating the prose. Unlike ``include_file``, the body
        is returned as-is so markdown structure (headings, code blocks,
        tables) renders normally.
        """
        target = _resolve(root, path)
        return target.read_text().rstrip()

    @env.macro  # type: ignore[misc]
    def list_dir(path: str, glob: str = "**/*") -> str:
        directory = _resolve(root, path)
        if not directory.is_dir():
            raise NotADirectoryError(f"macros: not a directory: {path!r}")
        files = _matching_files(directory, glob)
        if not files:
            return "_(no matching files)_"
        lines = []
        for f in files:
            rel_to_root = f.relative_to(root)
            rel_to_dir = f.relative_to(directory)
            lines.append(f"- `{rel_to_dir}` — `{rel_to_root}`")
        return "\n".join(lines)

    @env.macro  # type: ignore[misc]
    def include_dir(
        path: str,
        glob: str = "**/*",
        sort: str = "path",
        heading_level: int = 4,
    ) -> str:
        directory = _resolve(root, path)
        if not directory.is_dir():
            raise NotADirectoryError(f"macros: not a directory: {path!r}")
        files = _matching_files(directory, glob)
        if sort == "name":
            files = sorted(files, key=lambda p: p.name)
        elif sort != "path":
            raise ValueError(f"macros: unknown sort {sort!r}")
        if not files:
            return "_(no matching files)_"
        heading = "#" * max(1, min(6, heading_level))
        chunks = []
        for f in files:
            rel = f.relative_to(root)
            lang = _language_for(f)
            fence = f"```{lang}" if lang else "```"
            body = f.read_text().rstrip()
            chunks.append(f"{heading} `{rel}`\n\n{fence}\n{body}\n```")
        return "\n\n".join(chunks)

    pool = ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1))
    catalogs: dict[str, CaseCatalog] = {}
    outputs: dict[tuple[str, str], Future[str]] = {}

    def catalog_of(example: str) -> CaseCatalog:
        """Load a catalog once, and start proving its ``output`` cases."""
        if example not in catalogs:
            catalog = load_catalog(root, example)
            catalogs[example] = catalog
            for name in catalog.output:
                outputs[example, name] = pool.submit(run_checker, catalog, name)
        return catalogs[example]

    @env.macro  # type: ignore[misc]
    def checker_output(example: str, name: str) -> str:
        """What ``clauz3 prove`` prints for a case listed under ``output``."""
        catalog_of(example)
        printed = outputs[example, name].result()
        return f"``` {{ .text .checker-output }}\n{printed}\n```"

    @env.macro  # type: ignore[misc]
    def case(example: str, name: str) -> str:
        """One case: expected outcome, reason, program and any checker output."""
        catalog = catalog_of(example)
        key = catalog.outcome_of(name)
        outcome = OUTCOMES[key]
        reason = catalog.reasons[key][name]
        program = program_text(catalog.source(name).read_text())
        parts = [
            f'!!! {outcome.admonition} "{outcome.label}"\n\n    {reason}',
            f"```python\n{program}\n```",
        ]
        if name in catalog.output:
            parts += ["The checker prints:", checker_output(example, name)]
        return "\n\n".join(parts)

    @env.macro  # type: ignore[misc]
    def all_cases(example: str) -> str:
        """Every case of ``example``, in one section per expected outcome."""
        chunks = []
        for key, reasons in catalog_of(example).reasons.items():
            chunks.append(f"## {OUTCOMES[key].title}")
            chunks += [f"### `{name}`\n\n{case(example, name)}" for name in reasons]
        return "\n\n".join(chunks)
