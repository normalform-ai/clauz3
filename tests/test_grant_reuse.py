"""Standing grants: a permit rule with ``within`` kinds approves other programs.

A permit rule ``within [K] :- proves(C)`` is a grant (K, C). A program reuses
it when it proves C *and* makes no trusted call outside K. These tests build a
small errands layer in which email and court bookings are separate kinds, and
check the three cases the design note promises: an unrelated booking added to a
permitted email program is no longer permitted; a tool installed later whose
event subclasses an authorized class is covered; a tool with a new event class
goes to a person.
"""

from __future__ import annotations

import doctest
import textwrap
from collections.abc import Sequence
from pathlib import Path

import pytest

from clauz3 import events, spec
from clauz3._vendor.deal_solver import Conclusion
from clauz3.approvals import policy
from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.policy import (
    ApprovalPolicyError,
    approval_policy_from_dict,
    evaluate_policy,
    load_approval_policy,
)
from clauz3.approvals.rules import RuleSyntaxError, compile_rules, parse_rules
from clauz3.cli import main
from clauz3.events import Event, outside
from clauz3.prover import ProverConfigError, prove_text
from clauz3.spec import RelationError, effect

EVENTS = """
from clauz3.events import Event


class Email(Event):
    to: str


class Newsletter(Email):
    \"\"\"Installed after the grant was written: a kind of email.\"\"\"


class Booking(Event):
    day: str


class Post(Event):
    \"\"\"Installed after the grant was written: a new kind of action.\"\"\"

    channel: str
"""

EFFECTS = """
import clauz3
from clauz3.events import performs
from clauz3.fluent import effect as updates
from clauz3.fluent import fluent
from {pkg}.events import Booking, Email, Newsletter, Post

Notified = fluent("notified", value=bool, initial=False)
Booked = fluent("booked", value=bool, initial=False)


@clauz3.trusted
@updates(lambda to: Notified.set(to, True))
@performs(lambda to: Email(to))
def send_email(to: str, text: str) -> None:
    pass


@clauz3.trusted
@updates(lambda day: Booked.set(day, True))
@performs(lambda day: Booking(day))
def book_court(day: str) -> None:
    pass


@clauz3.trusted
def lookup(name: str) -> str:
    return ""


# Tools added later, without touching the approval rules.


@clauz3.trusted
@performs(lambda to: Newsletter(to))
def send_newsletter(to: str) -> None:
    pass


@clauz3.trusted
@performs(lambda channel: Post(channel))
def post_message(channel: str, text: str) -> None:
    pass
"""

CONTRACTS = """
from {pkg}.effects import (
    Booked,
    Notified,
    book_court,
    lookup,
    send_email,
    send_newsletter,
)
from {pkg}.events import Booking, Email, Newsletter, Post

from clauz3.events import outside
from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Lookups = effect(lookup)
SendEmail = effect(send_email)


@contract
def only_emails(addresses: list[str]) -> ContractSpec:
    return Email.all(lambda e: e.to in addresses)


@contract
def only_email_and_lookup() -> ContractSpec:
    return outside(Email, Lookups).empty()


# Clauses over effect(...), which a grant for the event class refuses.


@contract
def only_send_email_to(addresses: list[str]) -> ContractSpec:
    return SendEmail.all(lambda e: e.to in addresses)


@contract
def never_sends_to(address: str) -> ContractSpec:
    return SendEmail.where(lambda e: e.to == address).empty()


@contract
def by_name(count: int) -> ContractSpec:
    return effect("send_email").count() <= count


@contract
def newsletters_at_most(count: int) -> ContractSpec:
    return effect(send_newsletter).count() <= count


@contract
def only_emails_and_few_calls(addresses: list[str], count: int) -> ContractSpec:
    return ConjunctionSpec(
        (Email.all(lambda e: e.to in addresses), SendEmail.count() <= count)
    )


@contract
def never_notified(address: str) -> ContractSpec:
    return Notified.final[address] == False


@contract
def nobody_else_notified(address: str) -> ContractSpec:
    return ConjunctionSpec(
        (Notified.final.all(lambda n: n.key == address or n.value == False),)
    )


class Custom(ContractSpec):
    def solve(self, *, ctx):
        return effect().empty().solve(ctx=ctx)


@contract
def custom() -> ContractSpec:
    return Custom()


# Clauses that a grant for the event class accepts.


@contract
def never_booked(day: str) -> ContractSpec:
    return Booked.final[day] == False


@contract
def calls_at_most(count: int) -> ContractSpec:
    return effect().count() <= count


@contract
def lookups_and_bookings_at_most(count: int) -> ContractSpec:
    return ConjunctionSpec(
        (Lookups.count() <= count, effect(book_court).count() <= count)
    )
"""

GRANT = """
use mail = {pkg}.contracts.

permit email_pat "every email goes to Pat" within [mail.Email] :-
    proves(mail.only_emails(["pat@example.com"])).
"""

PAT = "pat@example.com"


@pytest.fixture
def layer(tmp_path: Path) -> tuple[Path, str]:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    for name, source in {
        "events": EVENTS,
        "effects": EFFECTS,
        "contracts": CONTRACTS,
    }.items():
        (package / f"{name}.py").write_text(textwrap.dedent(source.format(pkg=pkg)))
    return package, pkg


def _program(pkg: str, body: str) -> str:
    return (
        f"from {pkg}.effects import book_court, lookup, post_message, "
        "send_email, send_newsletter\n"
        "def main() -> None:\n" + textwrap.indent(textwrap.dedent(body), "    ")
    )


def _decide(layer: tuple[Path, str], rules: str, body: str) -> str | None:
    package, pkg = layer
    path = package.parent / "approval.rules"
    path.write_text(textwrap.dedent(rules.format(pkg=pkg)))
    decision = evaluate_policy(
        load_approval_policy(path),
        {
            "program": _program(pkg, body),
            "target": "main",
            "trusted_roots": [str(package)],
            "import_roots": [str(package.parent)],
        },
        authorized_layers=(ApprovedLayer((package,), (package.parent,)),),
    )
    return decision.decision.value if decision else None


# --- the three cases of the design -------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # The program the grant was written for.
        (f'send_email("{PAT}", "hi")', "auto_approved"),
        # It still proves "every email goes to Pat", but also books a court,
        # which the grant never authorized.
        (f'send_email("{PAT}", "hi")\nbook_court("saturday")', None),
        # A new tool whose event subclasses Email is covered automatically.
        (f'send_newsletter("{PAT}")', "auto_approved"),
        # ...and still bound by C: a newsletter to someone else is not.
        ('send_newsletter("sam@example.com")', None),
        # A new tool with a new event class falls outside K: ask a person.
        ('post_message("#general", "hi")', None),
        # A trusted call that declares no events is outside K too.
        (f'lookup("pat")\nsend_email("{PAT}", "hi")', None),
        # A call outside K made through a helper still counts...
        (
            "def errand() -> None:\n    book_court('monday')\n"
            f'send_email("{PAT}", "hi")\nerrand()',
            None,
        ),
        # ...unless the helper call cannot be reached.
        (
            "def errand() -> None:\n    book_court('monday')\n"
            f'send_email("{PAT}", "hi")\nif len("x") > 5:\n    errand()',
            "auto_approved",
        ),
        # A helper that makes only covered calls is fine.
        (
            f"def tell() -> None:\n    send_newsletter('{PAT}')\ntell()",
            "auto_approved",
        ),
        # A call outside K that cannot be reached does not count.
        (
            f'send_email("{PAT}", "hi")\nif len("x") > 5:\n    book_court("monday")',
            "auto_approved",
        ),
    ],
)
def test_a_grant_is_reused_only_within_its_kinds(
    layer: tuple[Path, str],
    body: str,
    expected: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _decide(layer, GRANT, body) == expected
    # An Ask must come from a failed obligation, not a swallowed error.
    assert "could not evaluate" not in capsys.readouterr().err


def test_without_kinds_the_booking_rides_along(
    layer: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """The problem a grant solves: the same rule without ``within`` permits the
    program that also books a court, and loading it says so."""
    legacy = GRANT.replace(" within [mail.Email]", "")
    body = f'send_email("{PAT}", "hi")\nbook_court("saturday")'
    assert _decide(layer, legacy, body) == "auto_approved"
    assert "permit rule 'email_pat' has no 'within' kinds" in capsys.readouterr().err


def test_an_effect_relation_is_a_kind(layer: tuple[Path, str]) -> None:
    """A tool with no events is authorized by naming its effect relation."""
    rules = GRANT.replace("[mail.Email]", "[mail.Email, mail.Lookups]")
    body = f'lookup("pat")\nsend_email("{PAT}", "hi")'
    assert _decide(layer, rules, body) == "auto_approved"


def test_kinds_may_come_from_an_events_module(layer: tuple[Path, str]) -> None:
    """As in the Orca example: ``use ev = ...events.`` names the classes."""
    rules = GRANT.replace(
        "use mail = {pkg}.contracts.",
        "use mail = {pkg}.contracts.\nuse ev = {pkg}.events.",
    ).replace("[mail.Email]", "[ev.Email]")
    assert _decide(layer, rules, f'send_newsletter("{PAT}")') == "auto_approved"
    assert _decide(layer, rules, 'post_message("#general", "hi")') is None


def test_an_empty_grant_permits_only_programs_that_do_nothing(
    layer: tuple[Path, str],
) -> None:
    rules = GRANT.replace("[mail.Email]", "[]")
    assert _decide(layer, rules, "pass") == "auto_approved"
    assert _decide(layer, rules, f'send_email("{PAT}", "hi")') is None


def test_a_kind_that_is_not_a_relation_goes_to_ask(layer: tuple[Path, str]) -> None:
    rules = GRANT.replace("[mail.Email]", "[mail.only_emails]")
    assert _decide(layer, rules, f'send_email("{PAT}", "hi")') is None


def test_deny_still_wins_over_a_grant(layer: tuple[Path, str]) -> None:
    rules = (
        GRANT
        + """
blocked("pat@example.com").
deny no_pat :- blocked(A), not proves(mail.only_emails(["sam@example.com"])).
"""
    )
    assert _decide(layer, rules, f'send_email("{PAT}", "hi")') == "auto_rejected"


# --- a clause must constrain the event class the grant authorizes ------------


def _grant(kinds: str, *clauses: str) -> str:
    body = ", ".join(f"proves(mail.{clause})" for clause in clauses)
    return (
        "use mail = {pkg}.contracts.\n"
        f'permit email_pat "email Pat" within [{kinds}] :- {body}.\n'
    )


@pytest.mark.parametrize(
    ("clause", "tool"),
    [
        (f'only_send_email_to(["{PAT}"])', "send_email"),
        ('never_sends_to("sam@example.com")', "send_email"),
        ("by_name(1)", "send_email"),
        # Performs a subclass of the authorized class.
        ("newsletters_at_most(1)", "send_newsletter"),
        # One part over the class does not excuse another over the function.
        (f'only_emails_and_few_calls(["{PAT}"], 1)', "send_email"),
    ],
)
@pytest.mark.parametrize("kinds", ["mail.Email", "mail.Email, mail.SendEmail"])
def test_a_clause_over_a_tool_cannot_constrain_an_event_class(
    layer: tuple[Path, str],
    kinds: str,
    clause: str,
    tool: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The rule does not fire even for a program that satisfies it, and even
    beside a clause that is written over the class."""
    rules = _grant(kinds, f'only_emails(["{PAT}"])', clause)
    assert _decide(layer, rules, f'send_email("{PAT}", "hi")') is None
    error = " ".join(capsys.readouterr().err.split())
    name = clause.partition("(")[0]
    assert f"grant clause mail.{name}(" in error
    assert (
        f"reads effect({tool}), but 'within' authorizes the event class Email, "
        f"which {tool} performs." in error
    )
    assert "Write the contract over Email (such as Email.all(...))" in error


@pytest.mark.parametrize(
    "clause", [f'nobody_else_notified("{PAT}")', 'never_notified("sam@example.com")']
)
@pytest.mark.parametrize(
    "body", ['send_newsletter("sam@example.com")', f'send_email("{PAT}", "hi")']
)
def test_a_clause_over_a_fluent_a_tool_updates_is_refused(
    layer: tuple[Path, str],
    clause: str,
    body: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A later tool need not update the fluent, so it would be unconstrained."""
    assert _decide(layer, _grant("mail.Email", clause), body) is None
    assert (
        "reads the fluent 'notified', which send_email updates, but 'within' "
        "authorizes the event class Email" in capsys.readouterr().err
    )


def test_a_contract_the_check_cannot_inspect_is_refused(
    layer: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _decide(layer, _grant("mail.Email", "custom()"), "pass") is None
    assert "cannot tell which tools Custom reads" in capsys.readouterr().err
    # Without an event class no later tool is covered, so nothing to check.
    assert _decide(layer, _grant("mail.SendEmail", "custom()"), "pass") == (
        "auto_approved"
    )


def test_a_later_tool_cannot_ride_on_a_clause_over_an_older_one(
    layer: tuple[Path, str],
) -> None:
    """The reproduction in normalform-ai/clauz3-manuscript#45."""
    rules = _grant("mail.Email", f'only_send_email_to(["{PAT}"])')
    assert _decide(layer, rules, 'send_newsletter("sam@example.com")') is None


@pytest.mark.parametrize(
    ("kinds", "clauses", "body", "expected"),
    [
        # Over the class: a newsletter to Pat passes, one to a stranger fails.
        (
            "mail.Email",
            [f'only_emails(["{PAT}"])'],
            f'send_newsletter("{PAT}")',
            "auto_approved",
        ),
        (
            "mail.Email",
            [f'only_emails(["{PAT}"])'],
            'send_newsletter("sam@example.com")',
            None,
        ),
        # effect() reads every call, so it bounds a later tool too.
        (
            "mail.Email",
            [f'only_emails(["{PAT}"])', "calls_at_most(1)"],
            f'send_newsletter("{PAT}")',
            "auto_approved",
        ),
        # Tools that perform no authorized class may be read by function.
        (
            "mail.Email, mail.Lookups",
            [f'only_emails(["{PAT}"])', "lookups_and_bookings_at_most(1)"],
            f'lookup("pat")\nsend_email("{PAT}", "hi")',
            "auto_approved",
        ),
        (
            "mail.Email",
            [f'only_emails(["{PAT}"])', 'never_booked("sunday")'],
            f'send_email("{PAT}", "hi")',
            "auto_approved",
        ),
        # The effect relation in both places covers no later tool.
        (
            "mail.SendEmail",
            [f'only_send_email_to(["{PAT}"])'],
            f'send_email("{PAT}", "hi")',
            "auto_approved",
        ),
        (
            "mail.SendEmail",
            [f'only_send_email_to(["{PAT}"])'],
            f'send_newsletter("{PAT}")',
            None,
        ),
    ],
)
def test_well_formed_grants_decide_as_before(
    layer: tuple[Path, str],
    kinds: str,
    clauses: list[str],
    body: str,
    expected: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _decide(layer, _grant(kinds, *clauses), body) == expected
    assert "could not evaluate" not in capsys.readouterr().err


def test_the_programs_own_guarantees_may_read_a_tool(layer: tuple[Path, str]) -> None:
    """Only the rule's clauses are the grant's constraint."""
    package, pkg = layer
    program = (
        f"import clauz3\nfrom {pkg} import contracts\n"
        + _program(pkg, f'send_email("{PAT}", "hi")')
    ).replace("def main", "@clauz3.guarantee(contracts.by_name(1))\ndef main")
    path = package.parent / "approval.rules"
    path.write_text(_grant("mail.Email", f'only_emails(["{PAT}"])').format(pkg=pkg))
    decision = evaluate_policy(
        load_approval_policy(path),
        {
            "program": program,
            "trusted_roots": [str(package)],
            "import_roots": [str(package.parent)],
        },
        authorized_layers=(ApprovedLayer((package,), (package.parent,)),),
    )
    assert decision is not None
    assert decision.decision.value == "auto_approved"


def test_policy_check_reports_a_clause_over_a_tool(
    layer: tuple[Path, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package, pkg = layer
    rules = tmp_path / "only.rules"
    rules.write_text(
        _grant("mail.Email", f'only_send_email_to(["{PAT}"])').format(pkg=pkg)
    )
    program = tmp_path / "prog.py"
    program.write_text(_program(pkg, 'send_newsletter("stranger@example.com")'))
    args = ["policy-check", str(program), "--policy", str(rules)]
    args += ["--trusted-root", str(package), "--import-root", str(tmp_path)]
    assert main([*args, "--expect", "ask"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("ask: ")
    assert "Write the contract over Email" in captured.err


# --- the prover-side contract ------------------------------------------------


def _prove(
    layer: tuple[Path, str], body: str, grant: Sequence[str] | None = None
) -> Conclusion:
    package, pkg = layer
    results = prove_text(
        _program(pkg, body),
        trusted_roots=[package],
        import_paths=[package.parent],
        source_name="<program>",
        grant=grant,
    )
    assert len(results) == 1
    return results[0].proof.conclusion


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f'send_email("{PAT}", "hi")', Conclusion.OK),
        (f'send_email("{PAT}", "hi")\nbook_court("sunday")', Conclusion.FAIL),
        ('for d in ["sat", "sun"]:\n    book_court(d)', Conclusion.FAIL),
        ('send_newsletter("x")', Conclusion.OK),
        ('post_message("#general", "hi")', Conclusion.FAIL),
        ('lookup("pat")', Conclusion.FAIL),
    ],
)
def test_prove_text_grant_adds_the_empty_complement_obligation(
    layer: tuple[Path, str], body: str, expected: Conclusion
) -> None:
    _, pkg = layer
    assert _prove(layer, body, grant=[f"{pkg}.events.Email"]) == expected


def test_a_grant_naming_nothing_loaded_is_a_configuration_error(
    layer: tuple[Path, str],
) -> None:
    with pytest.raises(ProverConfigError, match="does not name an attribute"):
        _prove(layer, "pass", grant=["no.such.Kind"])


def test_a_grant_kind_that_is_not_a_relation_is_a_configuration_error(
    layer: tuple[Path, str],
) -> None:
    _, pkg = layer
    with pytest.raises(ProverConfigError, match="authorizes event classes"):
        _prove(layer, "pass", grant=[f"{pkg}.contracts.only_emails"])


def test_the_complement_is_also_an_ordinary_contract(layer: tuple[Path, str]) -> None:
    """A trusted layer can state the same closure as a ``@contract``."""
    package, pkg = layer
    program = f"import clauz3\nfrom {pkg} import contracts\n" + _program(
        pkg, 'lookup("x")\nbook_court("monday")'
    ).replace(
        "def main", "@clauz3.guarantee(contracts.only_email_and_lookup())\ndef main"
    )
    results = prove_text(
        program, trusted_roots=[package], import_paths=[package.parent]
    )
    assert results[0].proof.conclusion == Conclusion.FAIL


@pytest.mark.parametrize("kind", [effect(), Event])
def test_outside_refuses_unbounded_kinds(kind: object) -> None:
    with pytest.raises(RelationError, match="cannot be grant kinds"):
        outside(kind)  # type: ignore[arg-type]


def test_a_misspelt_effect_kind_is_a_configuration_error(
    layer: tuple[Path, str],
) -> None:
    """Refused before proving, so the policy reports it instead of a SKIP."""
    package, pkg = layer
    contracts = package / "contracts.py"
    contracts.write_text(contracts.read_text() + "\nTypo = effect('lokup')\n")
    with pytest.raises(ProverConfigError, match="lokup"):
        _prove(layer, "pass", grant=[f"{pkg}.contracts.Typo"])


@pytest.mark.parametrize("module", [events, policy])
def test_doctests(module: object) -> None:
    result = doctest.testmod(module)  # type: ignore[arg-type]
    assert result.attempted > 0
    assert result.failed == 0


def test_tools_read_doctest() -> None:
    # Not ``testmod``: the solver registry in ``spec`` breaks its discovery.
    (example,) = doctest.DocTestFinder(recurse=False).find(
        spec.tools_read, globs=vars(spec).copy()
    )
    assert doctest.DocTestRunner().run(example).failed == 0


def test_outside_refuses_a_filtered_relation() -> None:
    class Ping(Event):
        host: str

    with pytest.raises(RelationError, match="authorizes event classes"):
        outside(Ping.where(lambda e: e.host == "x"))  # type: ignore[arg-type]


# --- syntax and compiled form ------------------------------------------------


def test_within_compiles_onto_every_permit_instance() -> None:
    compiled = compile_rules(
        """
        use t = m.
        contact("pat@x"). contact("sam@x").
        permit tell "one contact" within [t.Email, t.Lookups] :-
            contact(A), proves(t.only_email(A)).
        """
    )
    assert compiled["rules"] == [
        {
            "name": f"tell[A='{who}']",
            "decision": "auto_approved",
            "reason": "one contact",
            "within": ["t.Email", "t.Lookups"],
            "when_proven": [f"t.only_email('{who}')"],
        }
        for who in ("pat@x", "sam@x")
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("deny d within [t.Email] :- not proves(t.f()).", "only a permit has"),
        ("permit p within [u.Email] :- proves(t.f()).", "no 'use' alias for u.Email"),
        ("permit p within [t.a.Email] :- proves(t.f()).", "must be alias.Name"),
        ("permit p within [Email] :- proves(t.f()).", "must be alias.Name"),
        ("permit p within [t.A t.B] :- proves(t.f()).", "expected ','"),
        ("permit p within [t.A] :- c(1).", "needs proves"),
    ],
)
def test_within_static_errors(text: str, message: str) -> None:
    with pytest.raises(RuleSyntaxError, match=message):
        parse_rules("use t = m.\n" + text)


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (
            {"decision": "auto_rejected", "unless_proven": ["t.f()"], "within": []},
            "only a permit has 'within'",
        ),
        (
            {"decision": "auto_approved", "when_proven": ["t.f()"], "within": "t.A"},
            "must be a list",
        ),
        (
            {"decision": "auto_approved", "when_proven": ["t.f()"], "within": ["u.A"]},
            "has no import alias",
        ),
    ],
)
def test_within_json_errors(rule: dict[str, object], message: str) -> None:
    with pytest.raises(ApprovalPolicyError, match=message):
        approval_policy_from_dict(
            {"imports": {"t": "m"}, "rules": [{"name": "r", **rule}]}
        )


def test_policy_compile_warns_about_permits_without_kinds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "p.rules"
    path.write_text(
        "use t = m.\n"
        "permit open :- proves(t.f()).\n"
        "permit closed within [t.A] :- proves(t.f()).\n"
    )
    assert main(["policy-compile", str(path)]) == 0
    err = capsys.readouterr().err
    assert "permit rule 'open' has no 'within' kinds" in err
    assert "'closed'" not in err
