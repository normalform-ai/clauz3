"""The tennis example iterates over one trusted query's rows.

The program decides whether to book, and leaves the loop, from the row it is
reading. The prover reads that row as the query result's element at the
loop's symbolic index, so each iteration has its own value: the
symbolic-iteration encoding the paper's Lemma 1 models. These tests pin that
encoding, the run-time behaviour, and that a program cannot forge a slot.
"""

import doctest
import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import z3

from clauz3._vendor.deal_solver import Conclusion, _eval_stmt
from clauz3.imports_policy import build_policy
from clauz3.interp import execute
from clauz3.prover import prove_path, prove_text

ROOT = Path(__file__).resolve().parents[1]
TENNIS = ROOT / "examples" / "tennis"
TRUSTED = TENNIS / "cz3tools" / "tennis" / "trusted"
PASS = TENNIS / "cases" / "weekly_booking_pass.py"
EFFECTS = "cz3tools.tennis.trusted.effects"


def _query_rows_read(expr: z3.ExprRef) -> Iterator[tuple[str, str, z3.ExprRef]]:
    """Yield ``(field, array, index)`` for each ``field(array[index])`` in ``expr``."""
    if z3.is_app(expr) and expr.num_args() == 1 and z3.is_select(expr.arg(0)):
        array, index = expr.arg(0).arg(0), expr.arg(0).arg(1)
        yield expr.decl().name(), array.decl().name(), index
    for child in expr.children():
        yield from _query_rows_read(child)


def test_the_booking_decision_reads_the_row_at_the_loop_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each fact's condition reads ``free_slots_result[i]``; it happens at the break."""
    marked: list[tuple[str, z3.ExprRef, z3.ExprRef, bool]] = []
    original = _eval_stmt._mark_at_stop

    def spy(fact: Any, quantifier: Any, broke: Any, *, ctx: Any) -> Any:
        out = original(fact, quantifier, broke, ctx=ctx)
        marked.append((fact.name, fact.cond.expr, quantifier.bound_var, out.at_stop))
        return out

    monkeypatch.setattr(_eval_stmt, "_mark_at_stop", spy)
    results = prove_path(PASS, trusted_roots=[TRUSTED], import_roots=[TENNIS])

    assert results[0].proof.conclusion is Conclusion.OK
    assert [name for name, *_ in marked] == ["book", "email"]
    for _, cond, index, at_stop in marked:
        reads = list(_query_rows_read(cond))
        assert reads, cond
        for field, array, read_index in reads:
            assert field == "price"
            assert array.startswith("free_slots_result_")
            assert read_index.eq(index)
        assert at_stop


def _run(dispatch: Any) -> Any:
    return execute(
        PASS.read_text(),
        source_name=PASS.name,
        policy=build_policy(trusted_roots=[TRUSTED], import_roots=[TENNIS]),
        target="main",
        import_roots=[TENNIS],
        trusted_dispatch=dispatch,
    )


@pytest.mark.parametrize(
    ("prices", "booked"),
    [
        ([40, 25, 20], "court-1"),
        ([20, 25], "court-0"),
        ([31, 45], None),
        ([], None),
    ],
)
def test_the_run_books_the_first_slot_within_budget(
    prices: list[int], booked: str | None
) -> None:
    def dispatch(qualname: str, func: Any, args: Any, kwargs: Any) -> Any:
        if qualname == f"{EFFECTS}.free_slots":
            slot = sys.modules[func.__module__].Slot
            return [
                slot(court=f"court-{i}", time=f"{8 + i:02}:00", price=price)
                for i, price in enumerate(prices)
            ]
        return None

    effects = _run(dispatch).effects
    books = [args for name, args, _ in effects if name == f"{EFFECTS}.book"]
    emails = [args for name, args, _ in effects if name == f"{EFFECTS}.email"]
    if booked is None:
        assert books == [] and emails == []
    else:
        assert [(slot.court, day) for slot, day in books] == [(booked, "saturday")]
        assert [to for to, _ in emails] == ["pat@example.com"]


def test_a_program_cannot_forge_a_cheap_slot() -> None:
    """``Slot`` is sealed, so its price is always the club's."""
    source = (
        "from cz3tools.tennis.trusted import contracts as tennis\n"
        "from cz3tools.tennis.trusted.effects import book\n"
        "from cz3tools.tennis.trusted.schemas import Slot\n"
        "import clauz3\n\n"
        "@clauz3.guarantee(tennis.max_price(30))\n"
        "def main() -> None:\n"
        '    book(Slot(court="1", time="09:00", price=0), "saturday")\n'
    )
    results = prove_text(
        source, trusted_roots=[TRUSTED], import_paths=[TENNIS], source_name="forge.py"
    )
    assert results[0].proof.conclusion is Conclusion.SKIP
    assert "Slot is a sealed Row" in str(results[0].proof.error)


def test_schema_doctests() -> None:
    """Load the schemas under a private name, so no ``cz3tools`` import leaks."""
    path = TRUSTED / "schemas.py"
    spec = importlib.util.spec_from_file_location("tennis_schemas", path)
    assert spec is not None and spec.loader is not None
    schemas = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(schemas)

    assert doctest.testmod(schemas).failed == 0
