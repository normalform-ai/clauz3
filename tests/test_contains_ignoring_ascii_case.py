"""``contains_ignoring_ascii_case`` at run time, in proofs and in the oracle.

A plain ``needle in text`` relation is case-sensitive, so a lowercase DNA
sequence passes a screen for an uppercase motif. The predicate here is the
opt-in alternative; ``in`` keeps its exact meaning.
"""

from __future__ import annotations

import doctest
import inspect
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import z3

import clauz3
from clauz3 import contains_ignoring_ascii_case
from clauz3 import text as text_module
from clauz3._vendor.deal_solver._context import Context
from clauz3._vendor.deal_solver._exceptions import UnsupportedError
from clauz3._vendor.deal_solver._proxies import types
from clauz3._vendor.deal_solver._strings import string_val
from clauz3.differential_contracts import (
    ContractEvaluationError,
    EffectCall,
    check_contract,
)
from clauz3.spec import LambdaSpec, effect
from clauz3.text import fold_ascii_case

MOTIF = "GATTACA"
EMPTY = ""
MIXED = "Ga-T1"
ESZETT = "straße"
KELVIN_K = "K"  # "K".lower() == "k", but it is not an ASCII letter.

#: (text, needle, expected): one table for the function, the proof encoding
#: and the concrete oracle, so the three cannot drift apart.
CASES = [
    ("aaagattacattt", "GATTACA", True),
    ("AAAGATTACATTT", "gattaca", True),
    ("aaaGaTtAcAttt", "gAtTaCa", True),
    ("GATTACA", "GATTACA", True),
    ("acgtacgtacgt", "GATTACA", False),
    ("gattac", "GATTACA", False),
    ("", "GATTACA", False),
    ("anything", "", True),
    ("", "", True),
    ("xxga-t1xx", "Ga-T1", True),
    ("xxga_t1xx", "Ga-T1", False),
    ("STRASSE", "straße", False),
    ("eine STRAßE", "straße", True),
    ("ÄB", "äb", False),
    ("k", KELVIN_K, False),
    (KELVIN_K, "k", False),
]


@pytest.mark.parametrize(("text", "needle", "expected"), CASES)
def test_function(text: str, needle: str, expected: bool) -> None:
    assert contains_ignoring_ascii_case(text, needle) is expected


def test_fold_leaves_non_ascii_and_length_alone() -> None:
    assert fold_ascii_case("AZaz09-ÄİSS") == "azaz09-Äİss"
    assert len(fold_ascii_case("İ")) == 1  # "İ".lower() is two characters.


def test_doctests() -> None:
    result = doctest.testmod(text_module)
    assert result.attempted > 0
    assert result.failed == 0


def test_exported_from_the_package() -> None:
    assert clauz3.contains_ignoring_ascii_case is contains_ignoring_ascii_case
    assert "contains_ignoring_ascii_case" in clauz3.__all__


def _evaluate(predicate: Callable[[Any], Any], ctx: Context, **row: Any) -> z3.BoolRef:
    result = LambdaSpec.from_callable(predicate).evaluate(row=row, ctx=ctx)
    return z3.simplify(result.expr)


@pytest.mark.parametrize(("text", "needle", "expected"), CASES)
def test_proof_encoding_agrees_on_concrete_text(
    text: str, needle: str, expected: bool, ctx_factory: Callable[[], Context]
) -> None:
    ctx = ctx_factory()
    result = _evaluate(
        lambda e: contains_ignoring_ascii_case(e.seq, needle),
        ctx,
        seq=types.str.val(text, ctx=ctx),
    )
    assert z3.is_true(result) if expected else z3.is_false(result)


@pytest.mark.parametrize(("text", "needle", "expected"), CASES)
def test_literal_text_is_decided_without_the_solver(
    text: str, needle: str, expected: bool, ctx_factory: Callable[[], Context]
) -> None:
    # No simplification: the predicate itself must already be a constant, so a
    # goal over several literal facts never hands Z3 a regular expression.
    ctx = ctx_factory()
    spec = LambdaSpec.from_callable(
        lambda e: contains_ignoring_ascii_case(e.seq, needle)
    )
    result = spec.evaluate(row={"seq": types.str.val(text, ctx=ctx)}, ctx=ctx).expr
    assert z3.is_true(result) if expected else z3.is_false(result)


LONG_MOTIF = "GATTACAGATTACA"
CLEAN = "ATGGCTAGCTTGACCTAGGA"
HAZARD = "ATGCCGTAGATTACAGATTACATTGGC"
LIMS_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "lims"
PROVE_TIMEOUT_SECONDS = 60


@pytest.mark.parametrize(
    ("orders", "expected"),
    [
        ([CLEAN, HAZARD], "main: failed guarantee"),
        ([HAZARD, CLEAN], "main: failed guarantee"),
        ([CLEAN, LONG_MOTIF], "main: failed guarantee"),
        ([CLEAN, HAZARD.lower()], "main: failed guarantee"),
        ([HAZARD], "main: failed guarantee"),
        ([CLEAN, CLEAN.lower()], "main: proved!"),
        ([CLEAN, HAZARD, CLEAN, HAZARD, CLEAN, HAZARD], "main: failed guarantee"),
    ],
)
def test_several_literal_orders_are_decided_in_time(
    orders: list[str], expected: str, tmp_path: Path
) -> None:
    """A long motif over more than one order must return, not search forever.

    One clean and one hazardous order under a 14-letter motif ran for minutes
    without a result when each literal became a regex membership.
    """
    calls = "".join(f"    order_oligo({seq!r}, 5)\n" for seq in orders)
    program = tmp_path / "plan.py"
    program.write_text(
        "from tools.lims.trusted import contracts as lims\n"
        "from tools.lims.trusted.effects import order_oligo\n"
        "import clauz3\n\n\n"
        f"@clauz3.guarantee(lims.no_hazard_sequence_any_case({LONG_MOTIF!r}))\n"
        f"def main() -> None:\n{calls}"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "clauz3",
            "prove",
            "--trusted-root",
            str(LIMS_EXAMPLE / "tools/lims/trusted"),
            "--import-root",
            str(LIMS_EXAMPLE),
            str(program),
        ],
        capture_output=True,
        text=True,
        timeout=PROVE_TIMEOUT_SECONDS,
    )
    assert completed.stdout.startswith(expected), completed.stdout + completed.stderr


def test_plain_in_is_still_case_sensitive(ctx_factory: Callable[[], Context]) -> None:
    ctx = ctx_factory()
    result = _evaluate(
        lambda e: MOTIF in e.seq, ctx, seq=types.str.val("aaagattacattt", ctx=ctx)
    )
    assert z3.is_false(result)


def _symbolic(ctx: Context) -> tuple[Any, z3.BoolRef]:
    seq = types.str.var(name="seq", ctx=ctx.z3_ctx)
    found = _evaluate(
        lambda e: contains_ignoring_ascii_case(e.seq, MOTIF), ctx, seq=seq
    )
    return seq, found


def _check(*constraints: Any) -> z3.CheckSatResult:
    solver = z3.Solver()
    solver.set("timeout", 10_000)
    solver.add(*constraints)
    return solver.check()


def test_unknown_text_is_not_proved_clean(ctx_factory: Callable[[], Context]) -> None:
    # A sequence the proof knows nothing about may contain the motif, so
    # "never contains it" has a counterexample and the guarantee must fail.
    _, found = _symbolic(ctx_factory())
    assert _check(found) == z3.sat
    assert _check(z3.Not(found)) == z3.sat


@pytest.mark.parametrize("spelling", ["gattaca", "GATTACA", "GaTtAcA"])
def test_unknown_text_starting_with_any_spelling_is_found(
    spelling: str, ctx_factory: Callable[[], Context]
) -> None:
    seq, found = _symbolic(ctx_factory())
    starts = z3.PrefixOf(string_val(spelling), seq.expr)
    assert _check(starts, z3.Not(found)) == z3.unsat


def test_unknown_text_too_short_cannot_contain_it(
    ctx_factory: Callable[[], Context],
) -> None:
    seq, found = _symbolic(ctx_factory())
    assert _check(z3.Length(seq.expr) < len(MOTIF), found) == z3.unsat


def _upper(text: str) -> str:
    return text.upper()


@pytest.mark.parametrize(
    ("label", "predicate", "message"),
    [
        (
            "needle from the effect",
            lambda e: contains_ignoring_ascii_case(e.seq, e.other),
            "needs a fixed needle",
        ),
        (
            "one argument",
            lambda e: contains_ignoring_ascii_case(e.seq),  # type: ignore[call-arg]
            "takes two positional arguments",
        ),
        (
            "keyword argument",
            lambda e: contains_ignoring_ascii_case(e.seq, needle=MOTIF),
            "takes two positional arguments",
        ),
        (
            "integer text",
            lambda e: contains_ignoring_ascii_case(e.n, MOTIF),
            "compares two strings",
        ),
        (
            "integer needle",
            lambda e: contains_ignoring_ascii_case(e.seq, 3),  # type: ignore[arg-type]
            "compares two strings",
        ),
        ("another captured function", lambda e: _upper(e.seq) == MOTIF, "unsupported"),
        (
            "the function as a value",
            lambda e: contains_ignoring_ascii_case == e.seq,
            "unsupported contract literal",
        ),
    ],
)
def test_refused(
    label: str,
    predicate: Callable[[Any], Any],
    message: str,
    ctx_factory: Callable[[], Context],
) -> None:
    ctx = ctx_factory()
    with pytest.raises(UnsupportedError, match=message):
        _evaluate(
            predicate,
            ctx,
            seq=types.str.var(name="seq", ctx=ctx.z3_ctx),
            other=types.str.var(name="other", ctx=ctx.z3_ctx),
            n=types.int.val(3, ctx=ctx),
        )


def order(seq: str) -> None:
    raise AssertionError("the oracle must not call trusted effects")


ORDER = effect(order)
SIGNATURES = {"trusted.order": inspect.signature(order)}


def _orders(*sequences: str) -> list[EffectCall]:
    return [("trusted.order", (seq,), {}) for seq in sequences]


@pytest.mark.parametrize(("text", "needle", "expected"), CASES)
def test_oracle_agrees(text: str, needle: str, expected: bool) -> None:
    spec = ORDER.all(lambda e: contains_ignoring_ascii_case(e.seq, needle))
    assert check_contract(spec, _orders(text), SIGNATURES) is expected


def test_oracle_checks_every_call() -> None:
    spec = ORDER.all(lambda e: not contains_ignoring_ascii_case(e.seq, MOTIF))
    assert check_contract(spec, _orders("acgt", "ttaa"), SIGNATURES)
    assert not check_contract(spec, _orders("acgt", "ttgattacatt"), SIGNATURES)


def test_oracle_refuses_other_captured_functions() -> None:
    spec = ORDER.all(lambda e: _upper(e.seq) == MOTIF)
    with pytest.raises(ContractEvaluationError):
        check_contract(spec, _orders("acgt"), SIGNATURES)
