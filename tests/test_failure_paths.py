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
  already happened. A prefix-closed contract (``all``, ``empty``,
  ``distinct``, ``count() <= n``, ``sum <= n`` with non-negative
  contributions) is now checked on every such path, with the effects so far;
  other contracts keep their normal-completion reading.

``docs/design/failure-paths.md`` states the result these tests pin.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3.prover import ProofResult, prove_text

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
    """At least this many emails are sent: not prefix-closed."""
    return Email.count() >= count


@contract
def spend_at_most(limit: int) -> ContractSpec:
    """The charges add up to at most this much."""
    return Charge.sum(lambda c: c.amount) <= limit


@contract
def only_and_at_least(addresses: list[str], count: int) -> ContractSpec:
    """A conjunction with one prefix-closed and one non-prefix-closed part."""
    every = Email.all(lambda e: e.addr in addresses)
    return ConjunctionSpec((every, Email.count() >= count))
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


def _prove(tmp_path: Path, body: str, guarantee: str = "anything()") -> ProofResult:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(CONTRACTS.format(pkg=pkg))
    (package / "effects.py").write_text(EFFECTS)
    lines = "\n".join("    " + line for line in body.strip().splitlines())
    program = (
        "import clauz3\n"
        f"from {pkg} import contracts\n"
        f"from {pkg}.effects import ({NAMES})\n\n\n"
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


def test_an_email_sent_before_a_raise_is_rejected(tmp_path: Path) -> None:
    """The raising path sends the first email to someone not on the list."""

    body = """
addr = lookup_address()
send_email(addr, "first")
if addr != "bob@example.com":
    raise ValueError("second email would go astray")
send_email(addr, "second")
"""
    result = _prove(tmp_path, body, 'only(["bob@example.com"])')
    assert result.proof.conclusion == Conclusion.FAIL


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
    """``sum <= n`` with non-negative contributions is prefix-closed."""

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
    """``count() >= 1`` is not prefix-closed: a run that stops early may send none.

    Every trusted call may refuse, so on paths that stop early the email may
    not have been sent. The contract describes completed runs, as before.
    """

    body = """
send_email("bob@example.com", "hello")
lookup_address()
"""
    assert _prove(tmp_path, body, guarantee).proof.conclusion == Conclusion.OK


def test_the_prefix_closed_part_of_a_conjunction_is_checked_on_failure(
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
    (package / "contracts.py").write_text(
        CONTRACTS.format(pkg=pkg)
        + '''

@contract
def at_most(count: int) -> ContractSpec:
    """At most this many emails."""
    return Email.count() <= count
'''
    )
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
