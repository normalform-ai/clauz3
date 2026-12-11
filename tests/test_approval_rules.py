"""The Datalog-style approval rule language compiles to ground JSON policies.

Compilation is checked without the prover; a few end-to-end tests then show
that a compiled policy decides exactly as the JSON policy it stands for.
"""

import doctest
import json
from pathlib import Path

import pytest

from clauz3.approvals import rules
from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.policy import (
    ApprovalPolicyError,
    evaluate_policy,
    load_approval_policy,
)
from clauz3.approvals.rules import RuleSyntaxError, compile_rules, parse_rules
from clauz3.cli import main

ROOT = Path(__file__).resolve().parents[1]
EMAIL = ROOT / "examples" / "email"
EMAIL_TRUSTED = EMAIL / "cz3tools" / "email" / "trusted"
TENNIS = ROOT / "examples" / "tennis"
TENNIS_TRUSTED = TENNIS / "cz3tools" / "tennis" / "trusted"


def test_doctests() -> None:
    result = doctest.testmod(rules)
    assert result.attempted > 0
    assert result.failed == 0


def _rules(text: str) -> list[dict[str, object]]:
    compiled = compile_rules("use t = m.\n" + text)
    return compiled["rules"]  # type: ignore[return-value]


# --- compilation ------------------------------------------------------------


def test_permit_compiles_one_rule_per_solution() -> None:
    """Permit is existential: any one instance being entailed is enough."""
    compiled = _rules(
        """
        contact("pat@example.com"). contact("sam@example.com").
        permit tell :- contact(A), proves(t.only_email(A), t.max_bookings(1)).
        """
    )
    assert compiled == [
        {
            "name": "tell[A='pat@example.com']",
            "decision": "auto_approved",
            "when_proven": ["t.only_email('pat@example.com')", "t.max_bookings(1)"],
        },
        {
            "name": "tell[A='sam@example.com']",
            "decision": "auto_approved",
            "when_proven": ["t.only_email('sam@example.com')", "t.max_bookings(1)"],
        },
    ]


def test_deny_compiles_to_one_conjunction() -> None:
    """Some instance is not entailed iff the conjunction of all is not."""
    compiled = _rules(
        """
        blocked("ceo@example.com"). blocked("press@example.com").
        deny avoid "blocked" :- blocked(A), not proves(t.never_email(A)).
        """
    )
    assert compiled == [
        {
            "name": "avoid",
            "decision": "auto_rejected",
            "reason": "blocked",
            "unless_proven": [
                "t.never_email('ceo@example.com')",
                "t.never_email('press@example.com')",
            ],
        }
    ]


def test_set_term_is_a_sorted_list_literal() -> None:
    compiled = _rules(
        """
        weekend("sunday"). weekend("saturday").
        permit p :- proves(t.on_days({D | weekend(D)}), t.max_price(40.5)).
        """
    )
    assert compiled[0]["when_proven"] == [
        "t.on_days(['saturday', 'sunday'])",
        "t.max_price(40.5)",
    ]


def test_set_term_reads_an_outer_variable() -> None:
    """``{A | member(G, A)}`` collects the members of the bound group ``G``."""
    compiled = _rules(
        """
        group("club"). group("family").
        member("club", "pat@x"). member("club", "sam@x"). member("family", "jo@x").
        permit p :- group(G), proves(t.only_emails({A | member(G, A)})).
        """
    )
    assert [rule["when_proven"] for rule in compiled] == [
        ["t.only_emails(['pat@x', 'sam@x'])"],
        ["t.only_emails(['jo@x'])"],
    ]


def test_derived_relations_are_closed_recursively() -> None:
    compiled = _rules(
        """
        knows("me", "pat@x"). knows("pat@x", "sam@x"). knows("zed@x", "me").
        reach(X, Y) :- knows(X, Y).
        reach(X, Z) :- knows(X, Y), reach(Y, Z).
        permit p :- proves(t.only_emails({A | reach("me", A)})).
        """
    )
    assert compiled[0]["when_proven"] == ["t.only_emails(['pat@x', 'sam@x'])"]


def test_anonymous_variables_are_distinct() -> None:
    """The groups example of the design note: ``_`` matches anything, each time."""
    compiled = _rules(
        """
        member("club", "pat@x"). member("club", "sam@x"). member("family", "jo@x").
        group(G) :- member(G, _).
        pair(X, Y) :- member(X, _), member(_, Y).
        permit one_group :- group(G), proves(t.only({A | member(G, A)})).
        permit any_pair :- pair("family", Y), proves(t.only([Y])).
        """
    )
    assert [rule["name"] for rule in compiled] == [
        "one_group[G='club']",
        "one_group[G='family']",
        "any_pair[Y='jo@x']",
        "any_pair[Y='pat@x']",
        "any_pair[Y='sam@x']",
    ]


def test_anonymous_variables_never_alias_a_named_variable() -> None:
    """Review finding: ``_`` once became ``_1``, so a user's ``_1`` joined with
    it, the deny body had no solutions, and the deny rule vanished."""
    compiled = _rules(
        """
        member("club", "ceo@x").
        blocked("ceo@x").
        deny d :- member(_, _1), blocked(_1), not proves(t.never_email(_1)).
        """
    )
    assert compiled == [
        {
            "name": "d",
            "decision": "auto_rejected",
            "unless_proven": ["t.never_email('ceo@x')"],
        }
    ]


def test_errors_report_the_line() -> None:
    with pytest.raises(RuleSyntaxError, match="line 4: unexpected"):
        parse_rules('use t = m.\n% a comment\nc("a").\nc(1) ?')


def test_a_budget_fact_feeds_a_contract_argument() -> None:
    compiled = _rules("budget(40). permit p :- budget(B), proves(t.max_price(B)).")
    assert compiled[0]["when_proven"] == ["t.max_price(40)"]


def test_duplicate_instances_collapse() -> None:
    """A variable that never reaches a contract does not multiply rules."""
    compiled = _rules(
        """
        contact("a"). contact("b").
        permit p :- contact(A), proves(t.max_bookings(1)).
        """
    )
    assert [rule["when_proven"] for rule in compiled] == [["t.max_bookings(1)"]]


@pytest.mark.parametrize("decision", ["permit", "deny"])
def test_a_rule_with_no_solutions_compiles_to_nothing(decision: str) -> None:
    body = "proves(t.f(X))" if decision == "permit" else "not proves(t.f(X))"
    compiled = _rules(
        f"""
        p("a").
        q(X) :- p(X), p("never").
        {decision} r :- q(X), {body}.
        """
    )
    assert compiled == []


def test_string_escapes_reach_the_clause_as_python_literals() -> None:
    compiled = _rules(r'permit p :- proves(t.f("it\"s", [1, "a"])).')
    assert compiled[0]["when_proven"] == ["t.f('it\"s', [1, 'a'])"]


def test_imports_become_the_policy_import_map() -> None:
    compiled = compile_rules(
        "use a = x.y. use b = z. permit p :- proves(a.f(), b.g())."
    )
    assert compiled["imports"] == {"a": "x.y", "b": "z"}


# --- static errors ----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("permit p :- proves(t.f(X)).", r"\['X'\] not bound"),
        ("permit p :- c(1), not proves(t.f()).", "permit p: needs proves"),
        ("deny d :- proves(t.f()).", "deny d: needs exactly one"),
        (
            "deny d :- not proves(t.f()), not proves(t.g()).",
            "deny d: needs exactly one",
        ),
        ("permit p :- missing(X), proves(t.f(X)).", "no facts or rules for missing"),
        ("permit p :- proves(u.f()).", "no 'use' alias for u.f"),
        ("permit p :- proves(f()).", "needs a 'use' alias"),
        ("c(1). c(1, 2).", "used with 2 and 1 arguments"),
        ("c(X).", "must be ground"),
        ("c(1). d(X, Y) :- c(X).", r"\['Y'\] not in its body"),
        ("c(1). permit p :- proves(t.f({X | c(Y)})).", "must use X"),
        ("permit p :- proves(t.f()). permit p :- proves(t.g()).", "duplicate"),
        ("use t = n.", "duplicate 'use' alias"),
        ('c("unterminated).', "unexpected"),
        ("c(1)", "unexpected end"),
        ("c(1) d(2).", "expected '.'"),
        ("not(1).", "unexpected 'not'"),
        ('Contact("x").', "unexpected 'Contact'"),
        (
            "c(1). permit p :- c(A), proves(t.f({A | c(A)})).",
            "reuses a variable",
        ),
    ],
)
def test_static_errors(text: str, message: str) -> None:
    with pytest.raises(RuleSyntaxError, match=message):
        parse_rules("use t = m.\n" + text)


def test_rule_errors_are_policy_errors() -> None:
    """Every caller that reports a bad policy reports a bad rule file too."""
    assert issubclass(RuleSyntaxError, ApprovalPolicyError)


# --- loading, the CLI and end-to-end decisions ----------------------------


def test_load_approval_policy_reads_rules_by_suffix() -> None:
    policy = load_approval_policy(EMAIL / "approval.rules")
    assert [rule.name for rule in policy.rules] == [
        "deny_blocked_recipients",
        "auto_pass_internal",
    ]


def test_rules_suffix_is_case_insensitive(tmp_path: Path) -> None:
    path = tmp_path / "policy.RULES"
    path.write_text((EMAIL / "approval.rules").read_text())
    for name in ("blocked.csv", "colleagues.csv"):
        (tmp_path / name).write_text((EMAIL / name).read_text())
    assert len(load_approval_policy(path).rules) == 2


def test_load_missing_rules_file(tmp_path: Path) -> None:
    with pytest.raises(ApprovalPolicyError, match="not found"):
        load_approval_policy(tmp_path / "absent.rules")


def test_cli_policy_compile_warns_about_rules_with_no_solutions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "p.rules"
    path.write_text(
        'use t = m.\nb("x").\nq(X) :- b(X), b("y").\n'
        "deny d :- q(A), not proves(t.f(A)).\n"
    )
    assert main(["policy-compile", str(path)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["rules"] == []
    assert "deny d has no solutions" in captured.err


def test_anonymous_variables_are_shown_as_underscore() -> None:
    with pytest.raises(RuleSyntaxError, match=r"\['_'\] not in its body"):
        parse_rules("c(1). foo(_) :- c(X).")


def test_cli_policy_compile_prints_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["policy-compile", str(TENNIS / "approval.rules")]) == 0
    compiled = json.loads(capsys.readouterr().out)
    assert compiled == compile_rules((TENNIS / "approval.rules").read_text())


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("permit p :- proves(t.f(X)).", "not bound"),
        (None, "not found"),
        ("permit p :- proves(t.class(1)).", "not a valid expression"),
    ],
    ids=["bad-rule", "missing", "invalid-clause"],
)
def test_cli_policy_compile_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str | None, error: str
) -> None:
    path = tmp_path / "p.rules"
    if text is not None:
        path.write_text("use t = m.\n" + text)
    assert main(["policy-compile", str(path)]) == 2
    assert error in capsys.readouterr().err


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("only_bob_pass.py", "auto_approved"),
        ("policy_reject.py", "auto_rejected"),
        ("policy_ask.py", "ask"),
    ],
)
def test_email_rules_decide_like_the_json_policy(
    capsys: pytest.CaptureFixture[str], case: str, expected: str
) -> None:
    for policy in ("approval.rules", "approval-policy.json"):
        result = main(
            [
                "policy-check",
                str(EMAIL / "cases" / case),
                "--policy",
                str(EMAIL / policy),
                "--trusted-root",
                str(EMAIL_TRUSTED),
                "--import-root",
                str(EMAIL),
                "--expect",
                expected,
            ]
        )
        assert result == 0, (policy, capsys.readouterr())


def _tennis(guarantees: str, body: str) -> str:
    return (
        "from cz3tools.tennis.trusted import contracts as tennis\n"
        "from cz3tools.tennis.trusted.effects import book, email, free_slots\n"
        "import clauz3\n"
        f"{guarantees}"
        "def main() -> None:\n"
        f"{body}"
    )


_BOOK = (
    '    for s in free_slots("{day}", "08:00", "12:00"):\n'
    "        if s.price <= 30:\n"
    '            book(s, "{day}")\n'
    '            email("{to}", "Tennis at " + s.time)\n'
    "            break\n"
)


@pytest.mark.parametrize(
    ("day", "to", "expected"),
    [
        ("saturday", "pat@example.com", "auto_approved"),
        ("sunday", "sam@example.com", "auto_approved"),
        ("monday", "pat@example.com", None),  # not a weekend day: ask
        ("saturday", "stranger@example.com", None),  # not a contact: ask
        ("saturday", "ceo@example.com", "auto_rejected"),  # blocked: deny
    ],
)
def test_tennis_rules(day: str, to: str, expected: str | None) -> None:
    """The worked example: the program states no guarantee of its own, so every
    decision comes from entailment of the instantiated rule bodies."""
    program = _tennis("", _BOOK.format(day=day, to=to))
    decision = evaluate_policy(
        load_approval_policy(TENNIS / "approval.rules"),
        {
            "program": program,
            "target": "main",
            "trusted_roots": [str(TENNIS_TRUSTED)],
            "import_roots": [str(TENNIS)],
        },
        authorized_layers=(ApprovedLayer((TENNIS_TRUSTED,), (TENNIS,)),),
    )
    assert (decision.decision if decision else None) == expected
