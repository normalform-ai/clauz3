"""A stand-in ``gog`` for the Docs runtime tests; never calls Google.

``respond`` is the fake: it logs each invocation (its arguments and standard
input) as one JSON line, refuses any argument shape the effects do not emit,
and prints a canned JSON reply for the Docs subcommand.

``run`` calls it in process in place of ``subprocess.run``, which is how the
library's own suite uses it: no executable is looked up, so the real ``gog``
can never be reached, on any platform. ``install(directory)`` writes it as a
POSIX ``gog`` executable instead, for a test that runs a whole program; such a
test must put only that directory (and Python's) on ``PATH``.

``FAKE_GOG_REPLIES`` (a JSON object keyed by subcommand) overrides a reply,
and ``FAKE_GOG_FAIL`` names a subcommand that exits with status 1.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

#: What gog v0.11.0 prints in ``--json`` mode for each Docs subcommand used.
REPLIES: dict[str, object] = {
    "create": {
        "file": {
            "id": "1newDocId",
            "name": "Meeting notes 2026-12-12",
            "mimeType": "application/vnd.google-apps.document",
            "webViewLink": "https://docs.google.com/document/d/1newDocId/edit",
        }
    },
    "info": {
        "file": {
            "id": "1namedDocId",
            "name": "Team notes",
            "mimeType": "application/vnd.google-apps.document",
            "webViewLink": "https://docs.google.com/document/d/1namedDocId/edit",
        },
        "document": {"documentId": "1namedDocId", "title": "Team notes"},
    },
    "cat": {"text": "Agenda\n1. Status\n"},
    "write": {"documentId": "1newDocId", "written": 6, "replaced": False},
    "find-replace": {
        "documentId": "1newDocId",
        "find": "Risks",
        "replace": "Risks and blockers",
        "replacements": 1,
    },
}

#: The exact flags before ``--`` and the number of positional arguments after
#: it that each subcommand accepts, as the effects emit them. Any other shape
#: is refused, so a wrong flag or argument order fails the tests.
SHAPES: dict[str, tuple[list[str], int]] = {
    "create": (["--no-input", "--json"], 1),
    "info": (["--no-input", "--json"], 1),
    "cat": (["--no-input", "--json"], 1),
    "write": (["--no-input", "--json", "--file=-"], 1),
    "find-replace": (["--no-input", "--json", "--match-case"], 3),
}

SCRIPT = """#!{python}
import os, sys
sys.path.insert(0, {here!r})
from fake_gog import respond
sys.stdout.reconfigure(encoding="utf-8")
sys.exit(respond(sys.argv[1:], sys.stdin.buffer.read().decode("utf-8"), os.environ))
"""


def install(directory: Path) -> Path:
    """Write the fake ``gog`` into ``directory`` and return the log path."""
    script = directory / "gog"
    script.write_text(
        SCRIPT.format(python=sys.executable, here=str(Path(__file__).parent))
    )
    script.chmod(0o755)
    return directory / "gog.log"


def respond(argv: list[str], stdin: str, environ: Mapping[str, str]) -> int:
    """Log one invocation and print its reply; the fake ``gog``'s main."""
    log = Path(environ["FAKE_GOG_LOG"])
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "stdin": stdin}) + "\n")
    if argv[:1] != ["docs"] or len(argv) < 2:
        print(f"fake gog: unexpected command {argv!r}", file=sys.stderr)
        return 2
    command = argv[1]
    flags, positionals = SHAPES[command]
    if argv[2:] != [*flags, "--", *argv[len(flags) + 3 :]] or (
        len(argv) - len(flags) - 3 != positionals
    ):
        print(f"fake gog: unexpected arguments {argv!r}", file=sys.stderr)
        return 2
    if environ.get("FAKE_GOG_FAIL") == command:
        print(f"fake gog: {command} failed", file=sys.stderr)
        return 1
    replies = {**REPLIES, **json.loads(environ.get("FAKE_GOG_REPLIES", "{}"))}
    print(json.dumps(replies[command]))
    return 0


def run(
    args: Sequence[str],
    *,
    input: str,
    capture_output: bool,
    encoding: str,
    check: bool,
) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` for the effects' one call shape, answered in process.

    It accepts exactly the keywords ``effects._gog`` passes and insists on
    UTF-8, so a change to how gog is invoked fails the suite.
    """
    if list(args[:1]) != ["gog"] or not capture_output or encoding != "utf-8":
        raise AssertionError(f"unexpected gog invocation {args!r}, {encoding!r}")
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        returncode = respond(list(args[1:]), input, os.environ)
    if check and returncode != 0:
        raise subprocess.CalledProcessError(
            returncode, list(args), stdout.getvalue(), stderr.getvalue()
        )
    return subprocess.CompletedProcess(
        list(args), returncode, stdout.getvalue(), stderr.getvalue()
    )


def calls(log: Path) -> list[dict[str, object]]:
    """Every logged invocation, in order."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
