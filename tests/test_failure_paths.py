"""Obligations and effects on paths that stop before normal completion.

Two soundness gaps, both from the manuscript review (clauz3-manuscript#38,
point 3), and both the same mistake: a fact established *later* on a path
justified something that happens *earlier* on it.

* **Preconditions.** A trusted call's ``requires`` was discharged under all of
  the givens, including the call's own ``ensures`` and those of later calls.
  An ``ensures`` that holds only because the ``requires`` did then proves the
  ``requires``: ``f(-1)`` against ``requires(x >= 0)`` and
  ``ensures(result == x and result >= 0)`` reported ``proved!``. Now each
  obligation is discharged under the path condition and the givens of the
  calls before it.
* **Effects before a failure.** A path can end early: a ``raise``, a failed
  ``requires``, or a trusted call that refuses. Its earlier effects have
  already happened. A safety contract (``all``, ``empty``, ``distinct``,
  ``count() <= n``, ``sum <= n`` whatever the signs, and ``sum >= n`` once a
  contribution has lowered the total) is now checked on every such path,
  with the effects so far; other contracts keep their normal-completion
  reading.

``docs/design/failure-paths.md`` states the result these tests pin.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import z3

from clauz3 import spec
from clauz3._vendor.deal_solver import Conclusion
from clauz3._vendor.deal_solver._proxies import BoolSort
from clauz3.approvals.descriptions import SCOPE_NOTES, render_guarantees
from clauz3.prover import ProofResult, prove_text
from clauz3.sessions.terminal_bridge import render_request

ROOT = Path(__file__).resolve().parents[1]
HOME_ROOT = ROOT / "examples/home-automation"

CONTRACTS = '''
"""Contracts over the effects below, one per shape the tests need."""

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect
from clauz3.spec import no_guarantees as core_no_guarantees

from {pkg}.effects import charge, send_email

Email = effect(send_email)
Charge = effect(charge)


@contract
def anything() -> ContractSpec:
    """Impose nothing, so a conclusion comes from the conditions alone."""
    return core_no_guarantees()


@contract
def only(addresses: list[str]) -> ContractSpec:
    """Every email goes to one of these addresses."""
    return Email.all(lambda e: e.addr in addresses)


@contract
def at_least(count: int) -> ContractSpec:
    """At least this many emails are sent: not a safety contract."""
    return Email.count() >= count


@contract
def spend_at_most(limit: int) -> ContractSpec:
    """The charges add up to at most this much."""
    return Charge.sum(lambda c: c.amount) <= limit


@contract
def spend_cap_as_lower_bound(limit: int) -> ContractSpec:
    """The same cap written as a lower bound on the negated charges."""
    return Charge.sum(lambda c: 0 - c.amount) >= limit


@contract
def earn_at_least(limit: int) -> ContractSpec:
    """The charges add up to at least this much: a goal, not a cap."""
    return Charge.sum(lambda c: c.amount) >= limit


@contract
def only_and_at_least(addresses: list[str], count: int) -> ContractSpec:
    """A conjunction with one safety and one completion-only part."""
    every = Email.all(lambda e: e.addr in addresses)
    return ConjunctionSpec((every, Email.count() >= count))


@contract
def at_most(count: int) -> ContractSpec:
    """At most this many emails."""
    return Email.count() <= count


@contract
def unique_recipients() -> ContractSpec:
    """No address is emailed twice."""
    return Email.distinct(lambda e: e.addr)


@contract
def none() -> ContractSpec:
    """No email at all."""
    return Email.empty()
'''

EFFECTS = '''
import clauz3


@clauz3.trusted
def send_email(addr: str, msg: str) -> None:
    """Send an email."""
    pass


@clauz3.trusted
def charge(amount: int) -> None:
    """Spend money."""
    pass


@clauz3.trusted
def lookup_address() -> str:
    """An address the prover knows nothing about."""
    ...


@clauz3.trusted
def lookup_amount() -> int:
    """An amount the prover knows nothing about."""
    ...


@clauz3.requires(lambda x: x >= 0)
@clauz3.ensures(lambda x, result: result == x and result >= 0)
@clauz3.trusted
def checked_sqrt_input(x: int) -> int:
    """The reviewer's routine: accepts non-negative x, returns it, refuses the rest."""
    ...


@clauz3.ensures(lambda x, result: x >= 0)
@clauz3.trusted
def assert_non_negative(x: int) -> bool:
    """Returns only for a non-negative x, so it refuses every other."""
    ...


@clauz3.ensures(lambda addr, msg, result: addr == "bob@example.com")
@clauz3.trusted
def send_verified(addr: str, msg: str) -> bool:
    """Sends only to Bob, and refuses any other recipient."""
    ...
'''


NAMES = (
    "assert_non_negative, charge, checked_sqrt_input, lookup_address, "
    "lookup_amount, send_email, send_verified"
)


def _prove(
    tmp_path: Path, body: str, guarantee: str = "anything()", raises: str = ""
) -> ProofResult:
    """Prove ``main`` with ``body``; ``raises`` names exceptions it declares."""
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(EFFECTS)
    lines = "\n".join("    " + line for line in body.strip().splitlines())
    declared = f"@deal.raises({raises})\n" if raises else ""
    program = (
        "import clauz3\n"
        "import deal\n"
        f"from {pkg} import contracts\n"
        f"from {pkg}.effects import ({NAMES})\n\n\n"
        f"{declared}"
        f"@clauz3.guarantee(contracts.{guarantee})\n"
        "def main() -> None:\n"
        f"{lines}\n"
    )
    results = prove_text(
        program,
        trusted_roots=[package],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert len(results) == 1
    return results[0]


# ── A. a precondition is discharged by earlier facts only ────────────────────


def test_a_call_cannot_prove_its_own_precondition(tmp_path: Path) -> None:
    """The reviewer's example: the call's ``ensures`` used to discharge ``f(-1)``."""

    result = _prove(tmp_path, "checked_sqrt_input(-1)")
    assert result.proof.conclusion == Conclusion.FAIL


def test_a_satisfying_call_still_proves(tmp_path: Path) -> None:
    assert _prove(tmp_path, "checked_sqrt_input(3)").proof.conclusion == Conclusion.OK


def test_a_later_call_cannot_prove_an_earlier_precondition(tmp_path: Path) -> None:
    """``assert_non_negative(n)`` runs after the call that needs ``n >= 0``."""

    body = """
n = lookup_amount()
checked_sqrt_input(n)
assert_non_negative(n)
"""
    assert _prove(tmp_path, body).proof.conclusion == Conclusion.FAIL


def test_an_earlier_call_does_prove_a_later_precondition(tmp_path: Path) -> None:
    """The control: the same two calls in the other order."""

    body = """
n = lookup_amount()
assert_non_negative(n)
checked_sqrt_input(n)
"""
    assert _prove(tmp_path, body).proof.conclusion == Conclusion.OK


def test_a_later_call_in_a_branch_cannot_prove_an_earlier_precondition(
    tmp_path: Path,
) -> None:
    body = """
n = lookup_amount()
checked_sqrt_input(n)
if n > 5:
    assert_non_negative(n)
else:
    assert_non_negative(n)
"""
    assert _prove(tmp_path, body).proof.conclusion == Conclusion.FAIL


def test_a_helper_body_cannot_prove_the_helper_precondition(tmp_path: Path) -> None:
    """A helper's ``requires`` is checked on entry, before its body runs."""

    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(EFFECTS)
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import assert_non_negative, lookup_amount


@clauz3.requires(lambda x: x >= 0)
def helper(x: int) -> None:
    assert_non_negative(x)


@clauz3.guarantee(contracts.anything())
def main() -> None:
    helper(lookup_amount())
"""
    results = prove_text(
        program,
        trusted_roots=[package],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert results[0].proof.conclusion == Conclusion.FAIL


def test_an_assertion_cannot_be_proved_by_a_later_call(tmp_path: Path) -> None:
    """The same rule holds for ``assert``: it runs before the later call."""

    body = """
n = lookup_amount()
assert n >= 0
assert_non_negative(n)
"""
    assert _prove(tmp_path, body).proof.conclusion == Conclusion.FAIL


# ── B. effects that happen before a failure ──────────────────────────────────


def test_an_email_sent_before_a_refusing_send_is_checked(tmp_path: Path) -> None:
    """The second send refuses any recipient but Bob, after the first went out.

    Before, the second call's ``ensures`` (only Bob) was assumed on every
    path, so it proved the *first* email went to Bob too. A run with another
    address sends the first email and then fails: the ``only`` contract is
    already violated.
    """

    body = """
addr = lookup_address()
send_email(addr, "first")
send_verified(addr, "second")
"""
    result = _prove(tmp_path, body, 'only(["bob@example.com"])')
    assert result.proof.conclusion == Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_an_email_sent_before_a_declared_raise_is_rejected(tmp_path: Path) -> None:
    """The raising path sends the first email to someone not on the list.

    ``main`` declares the ``ValueError``, so the raise is not an obligation
    and the guarantee itself must reject the path. ``main`` before this change
    did the same (a declared raise path was a model of the givens); this pins
    that the every-path check keeps it. The test that needs the new
    obligation is the refusing second send above.
    """

    body = """
addr = lookup_address()
send_email(addr, "first")
if addr != "bob@example.com":
    raise ValueError("second email would go astray")
send_email(addr, "second")
"""
    result = _prove(tmp_path, body, 'only(["bob@example.com"])', raises="ValueError")
    assert result.proof.conclusion == Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_an_undeclared_raise_fails_as_an_obligation(tmp_path: Path) -> None:
    """Without the declaration the reachable raise is the failed obligation."""

    body = """
addr = lookup_address()
send_email(addr, "first")
if addr != "bob@example.com":
    raise ValueError("second email would go astray")
"""
    result = _prove(tmp_path, body, 'only(["bob@example.com"])')
    assert result.proof.conclusion == Conclusion.FAIL
    assert result.proof.description == "ValueError"


def test_a_lower_bound_is_checked_on_a_declared_raise_path(tmp_path: Path) -> None:
    """A declared raise is not a refusal: every guarantee holds on its path.

    ``at_least(1)`` is not a safety contract, so a refusing call is excused from
    it, but a path through a declared ``raise`` is checked as before: here
    it sends nothing.
    """

    body = """
addr = lookup_address()
if addr != "bob@example.com":
    raise ValueError("no email")
send_email(addr, "hello")
"""
    result = _prove(tmp_path, body, "at_least(1)", raises="ValueError")
    assert result.proof.conclusion == Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_a_send_after_the_check_proves(tmp_path: Path) -> None:
    """The control: once the check has returned, its ``ensures`` is a fact."""

    body = """
addr = lookup_address()
send_verified(addr, "first")
send_email(addr, "second")
"""
    result = _prove(tmp_path, body, 'only(["bob@example.com"])')
    assert result.proof.conclusion == Conclusion.OK


def test_a_spend_before_a_refusing_call_is_checked(tmp_path: Path) -> None:
    """``sum <= n`` is a running-total bound, checked before a refusal."""

    body = """
amount = lookup_amount()
if amount >= 0:
    charge(amount)
    assert_non_negative(10 - amount)
"""
    result = _prove(tmp_path, body, "spend_at_most(10)")
    assert result.proof.conclusion == Conclusion.FAIL


def test_a_spend_checked_before_it_happens_proves(tmp_path: Path) -> None:
    body = """
amount = lookup_amount()
if amount >= 0:
    assert_non_negative(10 - amount)
    charge(amount)
"""
    result = _prove(tmp_path, body, "spend_at_most(10)")
    assert result.proof.conclusion == Conclusion.OK


@pytest.mark.parametrize(
    "guarantee", ["at_least(1)", 'only_and_at_least(["bob@example.com"], 1)']
)
def test_a_lower_bound_keeps_its_normal_completion_reading(
    tmp_path: Path, guarantee: str
) -> None:
    """``count() >= 1`` is not a safety contract: a run that stops early may send none.

    Every trusted call may refuse, so on paths that stop early the email may
    not have been sent. The contract describes completed runs, as before.
    """

    body = """
send_email("bob@example.com", "hello")
lookup_address()
"""
    assert _prove(tmp_path, body, guarantee).proof.conclusion == Conclusion.OK


def test_the_safety_part_of_a_conjunction_is_checked_on_failure(
    tmp_path: Path,
) -> None:
    body = """
addr = lookup_address()
send_email(addr, "first")
send_verified(addr, "second")
"""
    result = _prove(tmp_path, body, 'only_and_at_least(["bob@example.com"], 1)')
    assert result.proof.conclusion == Conclusion.FAIL


def test_an_unsatisfiable_postcondition_is_still_vacuous(tmp_path: Path) -> None:
    """Refusing calls keep the givens satisfiable; the canary looks past that.

    ``assert_non_negative(-1)`` can only refuse. Every completing run is then
    impossible, which the proof reports rather than proving the guarantee for
    no run at all.
    """

    body = """
assert_non_negative(-1)
"""
    result = _prove(tmp_path, body, "at_least(1)")
    assert result.proof.conclusion == Conclusion.VACUOUS


def test_effects_in_a_loop_before_a_refusal_are_checked(tmp_path: Path) -> None:
    """A refusal in a later iteration does not excuse an earlier email."""

    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(
        EFFECTS
        + '''

class Person(clauz3.Row):
    email: str


@clauz3.trusted
def people() -> list[Person]:
    """Rows the prover knows nothing about."""
    return []
'''
    )
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import people, send_email, send_verified


@clauz3.guarantee(contracts.only(["bob@example.com"]))
def main() -> None:
    for person in people():
        send_email(person.email, "first")
        send_verified(person.email, "second")
"""
    results = prove_text(
        program,
        trusted_roots=[package],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert results[0].proof.conclusion == Conclusion.FAIL


def test_a_refusal_before_a_break_stops_the_loop(tmp_path: Path) -> None:
    """A refused call ends the loop, like the ``break`` it pre-empts.

    The control for loops that can break: if the second send refuses, the run
    stops there, so it cannot go on to a later iteration and send again. The
    stop index counts that iteration as the last one.
    """

    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(
        EFFECTS
        + '''

class Person(clauz3.Row):
    email: str


@clauz3.trusted
def people() -> list[Person]:
    """Rows the prover knows nothing about."""
    return []
'''
    )
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import lookup_address, people, send_email


@clauz3.guarantee(contracts.at_most(1))
def main() -> None:
    for person in people():
        send_email(person.email, "hello")
        lookup_address()
        break
"""
    results = prove_text(
        program,
        trusted_roots=[package],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert results[0].proof.conclusion == Conclusion.OK


@pytest.mark.parametrize(
    ("raises", "conclusion"),
    [("", Conclusion.OK), ("@deal.raises(ValueError)\n", Conclusion.FAIL)],
    ids=["no-raise", "declared-raise"],
)
def test_a_fluent_is_checked_on_a_declared_raise_path(
    raises: str, conclusion: Conclusion
) -> None:
    """The review's reproducer: the door stays unlocked when ``main`` raises.

    A final-state fluent is not a safety contract, but a declared raise is a way
    the program really ends, so the fluent must hold there (as it did before
    refusals were modelled). The control shows ``lock_door`` refusing is not
    what decides it: without the raise the same program proves.
    """

    body = "" if not raises else '    if flag:\n        raise ValueError("abort")\n'
    program = (
        "import clauz3\n"
        "import deal\n"
        "from tools.home.trusted import contracts as home\n"
        "from tools.home.trusted.effects import lock_door, unlock_door\n\n\n"
        f"{raises}"
        "@clauz3.guarantee(home.all_doors_locked_at_end())\n"
        "def main(flag: bool) -> None:\n"
        '    unlock_door("front")\n'
        f"{body}"
        '    lock_door("front")\n'
    )
    results = prove_text(
        program,
        import_paths=[HOME_ROOT],
        trusted_roots=[HOME_ROOT / "tools/home/trusted"],
    )
    assert results[0].proof.conclusion is conclusion
    if conclusion is Conclusion.FAIL:
        assert results[0].proof.description == "guarantee"


def _package(tmp_path: Path, extra_effects: str = "") -> str:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(EFFECTS + extra_effects)
    return pkg


def _prove_program(
    tmp_path: Path, pkg: str, program: str, *, observe: bool = False
) -> ProofResult:
    results = prove_text(
        program,
        capture_observations=observe,
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert len(results) == 1
    return results[0]


@pytest.mark.parametrize(
    ("argument", "rebound", "conclusion"),
    [("5", "-1", Conclusion.OK), ("-1", "5", Conclusion.FAIL)],
    ids=["entry-ok", "entry-bad"],
)
def test_a_helper_precondition_reads_the_arguments_on_entry(
    tmp_path: Path, argument: str, rebound: str, conclusion: Conclusion
) -> None:
    """Python checks ``requires`` before the body, against the passed value."""

    pkg = _package(tmp_path)
    program = f"""
import clauz3
from {pkg} import contracts


@clauz3.requires(lambda x: x >= 0)
def helper(x: int) -> None:
    x = {rebound}


@clauz3.guarantee(contracts.anything())
def main() -> None:
    helper({argument})
"""
    assert _prove_program(tmp_path, pkg, program).proof.conclusion is conclusion


ROWS = '''

class Person(clauz3.Row):
    email: str


@clauz3.ensures(lambda result: len(result) >= 1)
@clauz3.trusted
def some_people() -> list[Person]:
    """At least one row."""
    return []
'''


@pytest.mark.parametrize(
    ("call", "conclusion"),
    [
        ("assert_non_negative(-1)", Conclusion.VACUOUS),
        ("assert_non_negative(1)", Conclusion.OK),
    ],
    ids=["only-refusals", "returns"],
)
def test_the_canary_fixes_loop_refusal_flags_to_false(
    tmp_path: Path, call: str, conclusion: Conclusion
) -> None:
    """Inside a loop a refusal flag is a predicate of the index.

    With at least one row, ``assert_non_negative(-1)`` can only refuse, so no
    run completes: the canary must see past the per-iteration flags.
    """

    pkg = _package(tmp_path, ROWS)
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import assert_non_negative, some_people


@clauz3.guarantee(contracts.at_least(0))
def main() -> None:
    for person in some_people():
        {call}
"""
    assert _prove_program(tmp_path, pkg, program).proof.conclusion is conclusion


def test_differential_samples_exclude_refusals(tmp_path: Path) -> None:
    """A concrete replay runs every call, so its inputs come from no-refusal models.

    The send's condition is ``not refused``; the observation's assumptions
    must rule out every model in which it is false.
    """

    pkg = _package(tmp_path)
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import send_email


@clauz3.guarantee(contracts.only(["bob@example.com"]))
def main() -> None:
    send_email("bob@example.com", "hello")
"""
    observation = _prove_program(tmp_path, pkg, program, observe=True).observation
    assert observation is not None
    (effect,) = observation.effects
    solver = z3.Solver()
    solver.add(observation.assumptions, z3.Not(effect.cond.expr))
    assert solver.check() == z3.unsat


def test_a_guarantee_that_solves_no_contract_must_hold_on_every_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No silent fallback to the weaker, completion-only reading.

    The grammar makes every guarantee one ``@contract`` call, so this cannot
    happen through a program; capture is disabled to stand in for a guarantee
    driven through the theorem directly. ``at_least(1)`` normally excuses a
    path where a later call refuses (the control); without a contract to read
    its structure from, the whole guarantee must hold on every path, so the
    path that stops before the send fails it.
    """

    body = """
lookup_address()
send_email("bob@example.com", "hello")
"""
    (tmp_path / "control").mkdir()
    (tmp_path / "uncaptured").mkdir()
    assert (
        _prove(tmp_path / "control", body, "at_least(1)").proof.conclusion
        is Conclusion.OK
    )

    @contextmanager
    def capture_nothing() -> Iterator[list[spec.ContractSpec]]:
        yield []

    monkeypatch.setattr(spec, "capture_contracts", capture_nothing)
    result = _prove(tmp_path / "uncaptured", body, "at_least(1)")
    assert result.proof.conclusion is Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_a_spend_with_a_refund_after_a_failure_is_checked(tmp_path: Path) -> None:
    """The review's case: charges of -10 and 100, then a refusal, then -60.

    A completing run spends 30, within 50. A run that stops at the refusing
    call has spent 90. The bound is checked on the effects performed up to
    the failure, whatever their signs; it used to be exempt on any path with
    a negative contribution.
    """

    body = """
charge(-10)
charge(100)
assert_non_negative(5)
charge(-60)
"""
    result = _prove(tmp_path, body, "spend_at_most(50)")
    assert result.proof.conclusion is Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_a_spend_within_the_bound_at_every_point_proves(tmp_path: Path) -> None:
    """The control: every prefix of the charges stays within 50.

    A refund cannot rescue a prefix it does not belong to: the refund itself
    may refuse. So the bound holds only when the running total stays under
    it at each call, as here (-10, 50, 50, -10).
    """

    body = """
charge(-10)
charge(60)
assert_non_negative(5)
charge(-60)
"""
    result = _prove(tmp_path, body, "spend_at_most(50)")
    assert result.proof.conclusion is Conclusion.OK


#: Two sends on the path the later check would have ruled out.
LEAKED_SENDS = """
addr = lookup_address()
send_email(addr, "first")
if addr != "bob@example.com":
    send_email(addr, "second")
send_verified(addr, "check")
"""

#: A send only on the path the later check would have ruled out.
LEAKED_SEND = """
addr = lookup_address()
if addr != "bob@example.com":
    send_email(addr, "first")
send_verified(addr, "check")
"""


@pytest.mark.parametrize(
    ("body", "guarantee"),
    [
        (LEAKED_SENDS, "at_most(1)"),
        (LEAKED_SENDS, "unique_recipients()"),
        (LEAKED_SEND, "none()"),
    ],
    ids=["count", "distinct", "empty"],
)
def test_prefix_closed_contracts_are_checked_before_a_refusal(
    tmp_path: Path, body: str, guarantee: str
) -> None:
    """``send_verified`` refuses any address but Bob's, after the sends.

    Its ``ensures`` used to rule out the paths that send to someone else, so
    each contract proved. A run with another address performs those sends and
    then fails.
    """

    result = _prove(tmp_path, body, guarantee)
    assert result.proof.conclusion is Conclusion.FAIL
    assert result.proof.description == "guarantee"


@pytest.mark.parametrize(
    "guarantee",
    ["at_most(1)", "unique_recipients()", "none()"],
    ids=["count", "distinct", "empty"],
)
def test_prefix_closed_contracts_prove_after_the_check(
    tmp_path: Path, guarantee: str
) -> None:
    """The control: the check runs first, so its ``ensures`` is a fact."""

    body = """
addr = lookup_address()
send_verified(addr, "check")
if addr != "bob@example.com":
    send_email(addr, "first")
    send_email(addr, "second")
"""
    assert _prove(tmp_path, body, guarantee).proof.conclusion is Conclusion.OK


@pytest.mark.parametrize(
    ("order", "conclusion"),
    [("send-then-check", Conclusion.FAIL), ("check-then-send", Conclusion.OK)],
)
def test_a_refusal_in_an_unrolled_loop(
    tmp_path: Path, order: str, conclusion: Conclusion
) -> None:
    """``range(2)`` is unrolled: each copy of the body has its own refusal."""

    calls = (
        ['send_email(addr, "hi")', 'send_verified(addr, "check")']
        if order == "send-then-check"
        else ['send_verified(addr, "check")', 'send_email(addr, "hi")']
    )
    body = "for i in range(2):\n    addr = lookup_address()\n" + "".join(
        f"    {call}\n" for call in calls
    )
    result = _prove(tmp_path, body, 'only(["bob@example.com"])')
    assert result.proof.conclusion is conclusion


def test_an_encoding_fault_in_the_every_path_part_is_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The part checked on every path is encoded like the whole contract.

    An ordinary exception while encoding it becomes a refusal (SKIP), not a
    traceback out of ``prove_text``.
    """

    class Broken(spec.ContractSpec):
        def solve(self, *, ctx: object) -> BoolSort:
            raise ValueError("cannot encode this")

    def broken_part(self: spec.ConjunctionSpec) -> spec.ContractSpec:
        return Broken()

    monkeypatch.setattr(spec.ConjunctionSpec, "safety_part", broken_part)
    body = 'send_email("bob@example.com", "hello")'
    result = _prove(tmp_path, body, 'only_and_at_least(["bob@example.com"], 1)')
    assert result.proof.conclusion is Conclusion.SKIP
    assert "could not be encoded: ValueError: cannot encode this" in str(
        result.proof.error
    )


#: The review's refund program: a completing run spends 30, but a run that
#: stops at the refusing call has spent 90.
REFUND_AFTER_FAILURE = """
charge(-10)
charge(100)
assert_non_negative(5)
charge(-60)
"""


def test_a_spend_cap_written_as_a_lower_bound_is_checked_before_a_refusal(
    tmp_path: Path,
) -> None:
    """``sum(0 - amount) >= -50`` is ``sum(amount) <= 50``, and is checked so.

    The operator does not decide whether a bound is checked on paths that stop
    early; whether stopping early can violate it through an effect that
    happened does. Here a negative contribution (the 100 charge) lowers the
    total to -90 before the refusal.
    """

    result = _prove(tmp_path, REFUND_AFTER_FAILURE, "spend_cap_as_lower_bound(-50)")
    assert result.proof.conclusion is Conclusion.FAIL
    assert result.proof.description == "guarantee"


def test_a_lower_bound_cap_within_the_limit_at_every_point_proves(
    tmp_path: Path,
) -> None:
    """The control: the running total stays at or above -50 throughout."""

    body = """
charge(-10)
charge(60)
assert_non_negative(5)
charge(-60)
"""
    result = _prove(tmp_path, body, "spend_cap_as_lower_bound(-50)")
    assert result.proof.conclusion is Conclusion.OK


@pytest.mark.parametrize(
    ("body", "conclusion"),
    [
        ("charge(30)\nassert_non_negative(5)\ncharge(30)", Conclusion.OK),
        (
            "charge(30)\ncharge(-20)\nassert_non_negative(5)\ncharge(50)",
            Conclusion.FAIL,
        ),
    ],
    ids=["only-increases", "decreased-then-stopped"],
)
def test_a_lower_bound_goal_is_excused_until_the_total_decreases(
    tmp_path: Path, body: str, conclusion: Conclusion
) -> None:
    """``sum(amount) >= 50`` over non-negative charges is a goal, not a cap.

    A run that stops after 30 has only fallen short, which a lower bound
    excuses. Once a negative charge has been made, the effects so far must
    meet the bound: here a run can stop at 10.
    """

    result = _prove(tmp_path, body, "earn_at_least(50)")
    assert result.proof.conclusion is conclusion


def test_a_negative_upper_bound_cannot_be_proved(tmp_path: Path) -> None:
    """``sum <= n`` with ``n < 0`` needs a negative contribution to have happened.

    A run that refuses at its first call has a total of 0, above the bound,
    so ``charge(-60)`` cannot prove ``spend_at_most(-10)``. Before trusted
    calls could stop a run, it proved.
    """

    result = _prove(tmp_path, "charge(-60)", "spend_at_most(-10)")
    assert result.proof.conclusion is Conclusion.FAIL
    assert result.proof.description == "guarantee"


# ── what the approval card says about completion ─────────────────────────────


@pytest.mark.parametrize(
    ("guarantee", "scope"),
    [
        ('only(["bob@example.com"])', None),
        ("spend_at_most(50)", None),
        ("at_least(1)", "completion"),
        ("earn_at_least(0)", "partial"),
        ('only_and_at_least(["bob@example.com"], 1)', "partial"),
    ],
)
def test_the_proof_records_which_guarantees_hold_only_on_completion(
    tmp_path: Path, guarantee: str, scope: str | None
) -> None:
    """The approval card reads this to say "holds if the run completes"."""

    result = _prove(tmp_path, 'send_email("bob@example.com", "hello")', guarantee)
    assert result.ok
    expression = ast.unparse(ast.parse(f"contracts.{guarantee}", mode="eval"))
    assert result.scopes.get(expression) == scope


def test_a_fluent_guarantee_is_recorded_as_holding_on_completion() -> None:
    program = (
        "import clauz3\n"
        "from tools.home.trusted import contracts as home\n"
        "from tools.home.trusted.effects import lock_door, unlock_door\n\n\n"
        "@clauz3.guarantee(home.all_doors_locked_at_end())\n"
        "def main() -> None:\n"
        '    unlock_door("front")\n'
        '    lock_door("front")\n'
    )
    (result,) = prove_text(
        program,
        import_paths=[HOME_ROOT],
        trusted_roots=[HOME_ROOT / "tools/home/trusted"],
    )
    assert result.ok
    assert result.scopes == {"home.all_doors_locked_at_end()": "completion"}


CARD = {
    "request_id": "clr_1",
    "target": "main",
    "program": "unlock_door('front')",
    "guarantees": ["home.all_doors_locked_at_end()", "home.never_unlock('back')"],
    "contract_scopes": {"home.all_doors_locked_at_end()": "completion"},
}


def test_the_web_card_says_a_completion_guarantee_holds_if_the_run_completes() -> None:
    page = render_guarantees(CARD)
    first, second = page.split("\n")
    assert SCOPE_NOTES["completion"] in first
    assert "contract-scope" not in second


def test_the_terminal_card_says_a_completion_guarantee_needs_completion() -> None:
    card = render_request(CARD)
    locked, never = card.split("home.never_unlock")
    assert SCOPE_NOTES["completion"] in locked
    assert "Holds if" not in never


def test_the_web_and_python_cards_use_the_same_scope_notes() -> None:
    script = (ROOT / "src/clauz3/approvals/web/guarantees.js").read_text()
    for note in SCOPE_NOTES.values():
        assert f'"{note}"' in script


def test_overriding_the_old_safety_method_name_is_refused() -> None:
    """``prefix_closed_part`` was renamed; an override under it would be ignored."""

    with pytest.raises(TypeError, match="now called safety_part"):

        class Old(spec.ContractSpec):  # noqa: F841
            def prefix_closed_part(self) -> spec.ContractSpec:
                return self
