"""Pin which aggregate and loop contracts the prover refuses and which it encodes.

``docs/reference/effect-specs.md`` ("What the prover refuses") lists these
cases. The aggregate, ``shares_value`` and comparison rows have a case here, so
they cannot drift from the code; the fluent row is pinned in
``tests/test_fluents.py``.
A refused case ends in an ``UnsupportedError`` (``SKIP`` or ``PARTIAL``), never a
counterexample. An encoded case reaches the solver; its conclusion is pinned
too, so a refusal that is lifted later shows up as a changed row.
"""

from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3._vendor.deal_solver._exceptions import UnsupportedError
from clauz3.prover import ProofResult, prove_text

EFFECTS = """import clauz3


class Venue(clauz3.Row):
    name: str
    deposit: int


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
def search() -> list[Venue]:
    return []


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 5)
def some() -> list[Venue]:
    return []


@clauz3.trusted
def book(name: str, deposit: int) -> None:
    pass


@clauz3.trusted
def rate(score: float) -> None:
    pass


@clauz3.trusted
def note(name: str) -> None:
    pass
"""

CONTRACTS = """from clauz3.spec import contract, effect

Book = effect("book")
Note = effect("note")
Rate = effect("rate")


@contract
def at_most(n: int):
    return Book.count() <= n


@contract
def at_least(n: int):
    return Book.count() >= n


@contract
def deposits_at_most(n: int):
    return Book.sum(lambda b: b.deposit) <= n


@contract
def deposits_at_least(n: int):
    return Book.sum(lambda b: b.deposit) >= n


@contract
def deposits_over(n: int):
    return Book.sum(lambda b: b.deposit) > n


@contract
def scores_at_most(n: int):
    return Rate.sum(lambda r: r.score) <= n


@contract
def booked_and_noted():
    booked = Book.where(lambda e: True)
    noted = Note.where(lambda e: True)
    return booked.shares_value(noted, lambda e: e.name)


@contract
def no_more_than_notes():
    return Book.count() <= Note.count()


@contract
def not_exactly(n: int):
    return Book.count() != n
"""


@pytest.fixture
def layer(tmp_path: Path) -> Path:
    root = tmp_path / "venues"
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "effects.py").write_text(EFFECTS)
    (root / "contracts.py").write_text(CONTRACTS)
    return root


def prove(layer: Path, body: str, guarantee: str) -> ProofResult:
    program = (
        "import clauz3\n"
        "from venues.effects import search, some, book, note, rate\n"
        "from venues import contracts as rules\n\n\n"
        f"@clauz3.guarantee(rules.{guarantee})\n"
        "def main() -> None:\n"
        + "\n".join("    " + line for line in body.splitlines())
        + "\n"
    )
    (result,) = prove_text(program, trusted_roots=[layer], import_paths=[layer.parent])
    return result


BOOK_THEN_BREAK = (
    "for v in search():\n    book(v.name, 1)\n    if v.deposit <= 5:\n        break"
)
NESTED_PER_ROW = (
    "for v in search():\n    for w in some():\n"
    "        if 0 <= w.deposit and w.deposit <= 1:\n"
    "            book(w.name, w.deposit)"
)


@pytest.mark.parametrize(
    ("body", "guarantee", "message"),
    [
        # A lower bound over effects counted per iteration of a breaking loop.
        (BOOK_THEN_BREAK, "at_least(0)", "lower bound (>= or >)"),
        (BOOK_THEN_BREAK, "deposits_over(-1)", "lower bound (>= or >)"),
        # A row-dependent sum over a nested loop whose inner query is called
        # per outer row, so its length depends on the outer row.
        (NESTED_PER_ROW, "deposits_at_most(100)", "inner length depends"),
        # A row-dependent sum whose selector is not an int.
        (
            "for v in search():\n    if 0 <= v.deposit and v.deposit <= 1:\n"
            "        rate(v.deposit / 2)",
            "scores_at_most(100)",
            "needs an int selector",
        ),
        # shares_value over facts emitted in a loop.
        (
            "for v in search():\n    book(v.name, 1)\n    note(v.name)",
            "booked_and_noted()",
            "shares_value across quantified relations",
        ),
        # Only <=, <, >= and > against a value build a contract.
        ("book('a', 1)", "no_more_than_notes()", "unsupported contract literal"),
        ("book('a', 1)", "not_exactly(2)", "must return ContractSpec"),
    ],
    ids=[
        "count-lower-bound-off-break",
        "sum-lower-bound-off-break",
        "sum-nested-dependent-length",
        "sum-float-selector",
        "shares-value-in-loop",
        "two-aggregates",
        "not-equal",
    ],
)
def test_refused(layer: Path, body: str, guarantee: str, message: str) -> None:
    result = prove(layer, body, guarantee)
    assert result.proof.conclusion in {Conclusion.SKIP, Conclusion.PARTIAL}
    assert isinstance(result.proof.error, UnsupportedError)
    assert message in str(result.proof.error)


@pytest.mark.parametrize(
    ("body", "guarantee", "conclusion"),
    [
        # Row-dependent sum selectors are encoded by promotion, in both
        # directions, not refused.
        (
            "for v in search():\n    if 0 <= v.deposit and v.deposit <= 10:\n"
            "        book(v.name, v.deposit)",
            "deposits_at_most(200)",
            Conclusion.OK,
        ),
        (
            "for v in search():\n    if v.deposit >= 0:\n"
            "        book(v.name, v.deposit)",
            "deposits_at_least(0)",
            Conclusion.OK,
        ),
        # A lower bound in a loop without break is encoded.
        ("for v in search():\n    book(v.name, 1)", "at_least(0)", Conclusion.OK),
        # ...and the loop fact is load-bearing: the source may be empty.
        ("for v in search():\n    book(v.name, 1)", "at_least(1)", Conclusion.FAIL),
        # An upper bound over a breaking loop is encoded.
        (BOOK_THEN_BREAK, "deposits_at_most(20)", Conclusion.OK),
        # A lower bound over an effect that occurs only on the breaking
        # iteration is exact, so it is encoded.
        (
            "for v in search():\n    if v.deposit >= 1:\n"
            "        book(v.name, v.deposit)\n        break",
            "deposits_at_least(0)",
            Conclusion.OK,
        ),
        # The break refusal is per relation: here the loop only emits note().
        (
            "for v in search():\n    note(v.name)\n    if v.deposit >= 1:\n"
            "        break\nbook('x', 1)",
            "at_least(1)",
            Conclusion.OK,
        ),
        # A count over the same nested loop is encoded; only sums refuse it.
        (NESTED_PER_ROW, "at_most(100)", Conclusion.OK),
        # A nested loop over a result fetched once has an independent length.
        (
            "ws = some()\n" + NESTED_PER_ROW.replace("in some()", "in ws"),
            "deposits_at_most(100)",
            Conclusion.OK,
        ),
        # shares_value outside a loop is encoded.
        ("book('a', 1)\nnote('a')", "booked_and_noted()", Conclusion.OK),
    ],
    ids=[
        "sum-row-dependent-upper",
        "sum-row-dependent-lower",
        "count-lower-bound-no-break",
        "count-positive-lower-bound-no-break",
        "sum-upper-bound-off-break",
        "sum-lower-bound-at-stop",
        "lower-bound-other-relation-breaks",
        "count-nested-dependent-length",
        "sum-nested-independent-length",
        "shares-value-flat",
    ],
)
def test_encoded(
    layer: Path, body: str, guarantee: str, conclusion: Conclusion
) -> None:
    result = prove(layer, body, guarantee)
    assert result.proof.error is None, result.proof
    assert result.proof.conclusion is conclusion
