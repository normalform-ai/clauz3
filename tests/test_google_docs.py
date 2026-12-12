"""Google Docs beyond the library's own suite: the example, and approval grants.

``examples/meeting-notes`` has no trusted layer of its own; it proves against
the bundled Google Docs library. The run puts the library's fake ``gog`` first
on ``PATH``, so it exercises the real trusted bodies without calling Google.
The grant tests check that reading alone is one standing rule away from
auto-approval, because reads are their own event class.
"""

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.policy import evaluate_policy, load_approval_policy
from clauz3.imports_policy import build_policy
from clauz3.interp import UnsupportedNode, execute
from clauz3.prover import prove_path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/meeting-notes"
LIBRARY = ROOT / "src/clauz3/stdlib/google_workspace"
DOCS = LIBRARY / "cz3tools/google_workspace/docs/trusted"

#: Every case, its conclusion and its obligations.
CASES = {
    "meeting_notes_pass": (
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee, guarantee, guarantee",
    ),
    "edit_existing_fail": (Conclusion.FAIL, "guarantee"),
    "one_per_attendee_fail": (Conclusion.FAIL, "guarantee"),
    "wrong_title_fail": (Conclusion.FAIL, "guarantee"),
}


@pytest.fixture
def fake_gog() -> ModuleType:
    """The library's fake ``gog`` helpers, loaded from its tests directory."""
    spec = importlib.util.spec_from_file_location(
        "fake_gog", LIBRARY / "tests/fake_gog.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_case_is_pinned() -> None:
    assert {case.stem for case in (EXAMPLE / "cases").glob("*.py")} == set(CASES)


@pytest.mark.parametrize("case", sorted(CASES))
def test_case_conclusion_is_exact(case: str) -> None:
    results = prove_path(
        EXAMPLE / "cases" / f"{case}.py",
        trusted_roots=[DOCS],
        import_roots=[LIBRARY],
    )
    assert [(r.proof.conclusion, r.proof.description) for r in results] == [CASES[case]]


def test_example_creates_one_doc_and_appends_the_agenda(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_gog: ModuleType
) -> None:
    log = fake_gog.install(tmp_path)
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(tmp_path), str(Path(sys.executable).parent)])
    )
    monkeypatch.setenv("FAKE_GOG_LOG", str(log))
    # Only the shim (and Python) is on PATH, so the real gog cannot run.
    assert shutil.which("gog") == str(tmp_path / "gog")
    monkeypatch.setenv(
        "FAKE_GOG_REPLIES",
        json.dumps(
            {
                "create": {
                    "file": {
                        "id": "1newDocId",
                        "name": "Meeting notes: design review 2026-12-12",
                        "webViewLink": "https://docs.google.com/document/d/1newDocId/edit",
                    }
                }
            }
        ),
    )
    entry = EXAMPLE / "cases/meeting_notes_pass.py"
    outcome = execute(
        entry.read_text(),
        source_name=str(entry),
        policy=build_policy(trusted_roots=[DOCS], import_roots=[LIBRARY]),
        import_roots=[LIBRARY],
    )
    assert outcome.value == "https://docs.google.com/document/d/1newDocId/edit"
    calls = fake_gog.calls(log)
    assert [call["argv"][:2] for call in calls] == [
        ["docs", "create"],
        ["docs", "write"],
    ]
    assert calls[0]["argv"][-1] == "Meeting notes: design review 2026-12-12"
    assert calls[1]["argv"][-1] == "1newDocId"
    assert calls[1]["stdin"].startswith("Agenda\n1. Decisions")


READ_GRANT = """
use docs = cz3tools.google_workspace.docs.trusted.contracts.
use ev = cz3tools.google_workspace.docs.trusted.events.

permit docs_reads "read Google Docs" within [ev.Read] :-
    proves(docs.read_only()).
"""

IMPORTS = (
    "from cz3tools.google_workspace.docs.trusted.effects import (\n"
    "    append_text, create_doc, open_doc, read_doc,\n"
    ")\n"
)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('print(read_doc("1namedDocId"))', "auto_approved"),
        ('doc = open_doc("1namedDocId")\nprint(read_doc(doc.id))', "auto_approved"),
        ('create_doc("Notes")', None),
        ('append_text(open_doc("1namedDocId"), "x")', None),
    ],
)
def test_reading_alone_is_auto_approved_by_one_grant(
    tmp_path: Path,
    body: str,
    expected: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rules = tmp_path / "approval.rules"
    rules.write_text(READ_GRANT)
    program = (
        IMPORTS
        + "\n\ndef main() -> None:\n"
        + "".join(f"    {line}\n" for line in body.splitlines())
    )
    decision = evaluate_policy(
        load_approval_policy(rules),
        {
            "program": program,
            "target": "main",
            "trusted_roots": [str(DOCS)],
            "import_roots": [str(LIBRARY)],
        },
        authorized_layers=(ApprovedLayer((DOCS,), (LIBRARY,)),),
    )
    assert (decision.decision.value if decision else None) == expected
    # An Ask must come from a failed obligation, not a swallowed error.
    assert "could not evaluate" not in capsys.readouterr().err


FORGED = """
from cz3tools.google_workspace.docs.trusted.contracts import only_new_docs
from cz3tools.google_workspace.docs.trusted.effects import append_text
from cz3tools.google_workspace.docs.trusted.schemas import Doc

import clauz3


@clauz3.guarantee(only_new_docs())
def main() -> None:
    forged = Doc(id="1existingDocId", title="Budget", url="", origin="created")
    append_text(forged, "an edit to an existing document")
"""


def test_a_program_cannot_forge_a_new_doc(tmp_path: Path) -> None:
    """``Doc`` is sealed, so ``origin`` cannot be claimed by the program."""
    entry = tmp_path / "forged.py"
    entry.write_text(FORGED)
    (result,) = prove_path(entry, trusted_roots=[DOCS], import_roots=[LIBRARY])
    assert result.proof.conclusion is Conclusion.SKIP
    assert "Doc is a sealed Row" in str(result.proof.error)
    with pytest.raises(UnsupportedNode, match="Doc is a sealed Row"):
        execute(
            FORGED,
            source_name=str(entry),
            policy=build_policy(trusted_roots=[DOCS], import_roots=[LIBRARY]),
            import_roots=[LIBRARY],
        )
