"""stdlib:orca's worker approval policy and the hand-off card line.

The policy auto-approves a restricted Orca worker's routine mail to its own
coordinator, but never a dispatch, a denial, or a program that also uses the
other layers it names. The approval card shows the fixed Delegate line for
any program that hands work to an Orca worker.
"""

import json
from pathlib import Path

import pytest

from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.decisions import Decision
from clauz3.approvals.policy import (
    ApprovalPolicy,
    approval_policy_from_dict,
    evaluate_policy,
    load_approval_policy,
)
from clauz3.approvals.service import _render_card
from clauz3.runner import build_approval_request

STDLIB = Path(__file__).resolve().parents[1] / "src/clauz3/stdlib"
LIBRARIES = ("orca", "git", "filesystem")
TRUSTED = tuple(STDLIB / name / f"cz3tools/{name}/trusted" for name in LIBRARIES)
IMPORTS = tuple(STDLIB / name for name in LIBRARIES)
LAYER = ApprovedLayer(TRUSTED, IMPORTS)
POLICY_PATH = STDLIB / "orca/cz3tools/orca/worker-approval-policy.json"
POLICY = load_approval_policy(POLICY_PATH)

HEADER = (
    "from cz3tools.orca.trusted import contracts as orca\n"
    "from cz3tools.orca.trusted.effects import (\n"
    "    dispatch, read_output, reply_to_coordinator, report_to_coordinator,\n"
    "    worker_done\n"
    ")\n"
    "from cz3tools.git.trusted import contracts as git_rules\n"
    "from cz3tools.git.trusted.effects import git, git_push\n"
    "from cz3tools.filesystem.trusted.effects import read_file, write_file\n\n"
    "import clauz3\n\n\n"
)
DONE = '    worker_done("task_abc", "ctx_123", "succeeded", "Done", "Committed.")\n'


def _decide(program: str, policy: ApprovalPolicy = POLICY) -> Decision | None:
    request = {
        "program": program,
        "target": "main",
        "trusted_roots": [str(p) for p in TRUSTED],
        "import_roots": [str(p) for p in IMPORTS],
    }
    decision = evaluate_policy(policy, request, authorized_layers=(LAYER,))
    return None if decision is None else decision.decision


@pytest.mark.parametrize(
    "guarantees,body",
    [
        ("@clauz3.guarantee(orca.only_to_coordinator())\n", DONE),
        (
            "@clauz3.guarantee(orca.only_to_coordinator())\n"
            "@clauz3.guarantee(orca.protocol_messages_at_most(2))\n",
            '    reply_to_coordinator("task_abc", "ctx_123", "msg_1", "Yes.")\n' + DONE,
        ),
        # Entailment, not text: the program need not state the policy's clauses.
        (
            '@clauz3.guarantee(orca.only_task("task_abc", "ctx_123"))\n',
            '    report_to_coordinator("task_abc", "ctx_123", "status", "Half", "x")\n',
        ),
    ],
    ids=["worker_done", "reply_and_done", "report_entailed"],
)
def test_routine_protocol_is_auto_approved(guarantees: str, body: str) -> None:
    program = HEADER + guarantees + "def main() -> None:\n" + body
    assert _decide(program) == Decision.AUTO_APPROVED


REPORT = '    report_to_coordinator("task_abc", "ctx_123", "{}", "x", "y")\n'


@pytest.mark.parametrize(
    "clause,body",
    [
        (
            "orca.only_to_coordinator()",
            '    dispatch("local", "name:x", "claude", "new-child", "Fix it.")\n'
            + DONE,
        ),
        ("orca.no_inspection()", '    print(read_output("ctx_999", 50))\n' + DONE),
        (
            'orca.only_report_types(["status", "escalation", "question"])',
            REPORT.format("merge_ready"),
        ),
        ("orca.protocol_messages_at_most(3)", DONE * 4),
        ("git.no_git()", '    print(git("status", [], "."))\n' + DONE),
        ("git.no_push()", '    git_push("origin", "main", ".")\n' + DONE),
        ("fs.no_reads()", '    print(read_file("notes.md"))\n' + DONE),
        ("fs.read_only()", '    write_file("notes.md", "x")\n' + DONE),
    ],
    ids=[
        "dispatch",
        "inspect_other_worker",
        "merge_ready",
        "too_many_messages",
        "git",
        "git_push",
        "read_file",
        "write_file",
    ],
)
def test_each_clause_is_load_bearing(clause: str, body: str) -> None:
    """Every clause is needed: removing it alone lets the program through."""
    program = (
        HEADER + "@clauz3.guarantee(orca.no_guarantees())\ndef main() -> None:\n" + body
    )
    assert _decide(program) is None
    data = json.loads(POLICY_PATH.read_text())
    [rule] = data["rules"]
    rule["when_proven"].remove(clause)
    assert _decide(program, approval_policy_from_dict(data)) == Decision.AUTO_APPROVED


def test_layers_the_policy_does_not_name_are_not_bounded() -> None:
    """Documents the limitation the README warns about.

    With gh also selected, a gh call next to worker_done is approved: the rule
    proves nothing about a layer it does not name. Sessions with more layers
    must add a clause for each of their effects.
    """
    gh = STDLIB / "gh"
    layer = ApprovedLayer((*TRUSTED, gh / "cz3tools/gh/trusted"), (*IMPORTS, gh))
    program = (
        HEADER
        + "from cz3tools.gh.trusted.effects import gh\n\n\n"
        + "@clauz3.guarantee(orca.only_to_coordinator())\ndef main() -> None:\n"
        + '    gh("pr", "comment", ["1", "--body", "x"], "o/r")\n'
        + DONE
    )
    request = {
        "program": program,
        "target": "main",
        "trusted_roots": [str(p) for p in layer.trusted_roots],
        "import_roots": [str(p) for p in layer.import_roots],
    }
    decision = evaluate_policy(POLICY, request, authorized_layers=(layer,))
    assert decision is not None and decision.decision == Decision.AUTO_APPROVED


def test_hand_off_card_shows_the_delegate_line() -> None:
    program = (
        "from cz3tools.orca.trusted import contracts as orca\n"
        "from cz3tools.orca.trusted.effects import dispatch\n\n"
        "import clauz3\n\n\n"
        "@clauz3.guarantee(orca.dispatches_at_most(1))\n"
        "def main() -> None:\n"
        '    dispatch("local", "name:x", "claude", "new-child", "Fix it.")\n'
    )
    request = build_approval_request(
        source=program,
        source_name="plan.py",
        target="main",
        proofs=[],
        trusted_roots=[TRUSTED[0]],
        import_roots=[IMPORTS[0]],
    )
    card = _render_card(request)
    # Its own labelled note, not one more bullet under "Verified limits".
    assert (
        "<aside class='domain-notices' role='note'><h3>Beyond this approval</h3>"
        in card
    )
    assert "<li>After hand-off" not in card
    assert (
        "After hand-off, the Orca worker acts under its own permissions; "
        "this approval does not limit what it does."
    ) in card


def test_protocol_card_has_no_delegate_line() -> None:
    program = (
        HEADER
        + "@clauz3.guarantee(orca.only_to_coordinator())\ndef main() -> None:\n"
        + DONE
    )
    request = build_approval_request(
        source=program,
        source_name="plan.py",
        target="main",
        proofs=[],
        trusted_roots=list(TRUSTED),
        import_roots=list(IMPORTS),
    )
    assert "domain-notices" not in _render_card(request)


def test_workspace_styles_the_notice() -> None:
    """Cards in the workspace UI are styled by workspace.css, not the page CSS."""
    css = (STDLIB.parent / "sessions/web/workspace.css").read_text()
    assert ".request-card .domain-notices {" in css
