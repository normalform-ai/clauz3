"""Counterexample model rendering."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import z3

from clauz3._vendor.deal_solver import Conclusion
from clauz3._vendor.deal_solver import _theorem as theorem
from clauz3._vendor.deal_solver._model import (
    MAX_ROWS_SHOWN,
    Model,
    MoreRows,
    query_lengths,
)
from clauz3._vendor.deal_solver._strings import string_sort, string_val
from clauz3._vendor.deal_solver._theorem import _fewest_rows
from clauz3.diagnostics import proof
from clauz3.prover import prove_text


def test_model_renders_z3_datatype_value_without_raising() -> None:
    """Rows remain display strings, with decoded string fields (#14, #209)."""
    user_row = z3.Datatype("UserRow")
    user_row.declare(
        "mk_userrow",
        ("name", string_sort()),
        ("email", string_sort()),
        ("consented", z3.BoolSort()),
    )
    user_row = user_row.create()

    s = z3.Solver()
    row = z3.Const("row", user_row)
    s.add(
        row
        == user_row.mk_userrow(
            string_val("Bob"),
            string_val("bob@example.com"),
            z3.BoolVal(True),
        )
    )
    assert s.check() == z3.sat

    model = Model(s.model())
    rendered = dict(model)
    # Preserve the display-string representation instead of constructing a Row.
    assert "row" in rendered
    row_value = rendered["row"]
    assert isinstance(row_value, str)
    assert "mk_userrow" in row_value
    assert "bob@example.com" in row_value


def test_model_str_does_not_raise_on_datatype_value() -> None:
    """Same scenario, exercised through ``str(model)`` which is the path
    `clauz3 prove`'s CLI hits when it prints a failed-guarantee example."""
    user_row = z3.Datatype("UserRow")
    user_row.declare("mk_userrow", ("email", string_sort()))
    user_row = user_row.create()

    s = z3.Solver()
    row = z3.Const("row", user_row)
    s.add(row == user_row.mk_userrow(string_val("ann@example.com")))
    assert s.check() == z3.sat

    rendered = str(Model(s.model()))
    assert "ann@example.com" in rendered


def test_model_still_renders_primitive_sorts_via_eval() -> None:
    """The eval path is preserved for primitive Z3 sorts that GLOBALS does
    know about (Int, Real, etc.) — only the unrenderable datatype case
    falls back to ``str``."""
    s = z3.Solver()
    n = z3.Int("n")
    s.add(n == 42)
    assert s.check() == z3.sat
    rendered = dict(Model(s.model()))
    assert rendered == {"n": 42}


def _render(value: z3.ExprRef) -> object:
    variable = z3.Const("value", value.sort())
    solver = z3.Solver(ctx=value.ctx)
    solver.add(variable == value)
    assert solver.check() == z3.sat
    return dict(Model(solver.model()))["value"]


@pytest.mark.parametrize("custom_context", [False, True])
def test_model_decodes_strings_in_lists_and_nested_lists(custom_context: bool) -> None:
    ctx = z3.Context() if custom_context else None
    texts = ["AB", "", "\ud800\U00030000\U0010ffff"]
    values = z3.Concat(*(z3.Unit(string_val(text, ctx)) for text in texts))
    assert _render(values) == texts
    assert _render(z3.Unit(values)) == [texts]
    assert _render(z3.Empty(z3.SeqSort(string_sort(ctx)))) == []


@pytest.mark.parametrize("custom_context", [False, True])
def test_model_decodes_string_dictionary_keys_and_values(custom_context: bool) -> None:
    ctx = z3.Context() if custom_context else None
    entry = z3.Datatype("dict_val__str", ctx=ctx)
    entry.declare("new", ("exists", z3.BoolSort(ctx)), ("value", string_sort(ctx)))
    entry_sort = entry.create()
    items = z3.K(
        string_sort(ctx), entry_sort.new(z3.BoolVal(False, ctx), string_val("", ctx))
    )
    key, value = "key\U00030000", "value\U0010ffff"
    items = z3.Store(
        items,
        string_val(key, ctx),
        entry_sort.new(z3.BoolVal(True, ctx), string_val(value, ctx)),
    )
    assert _render(items) == {key: value}


@pytest.mark.parametrize("custom_context", [False, True])
def test_model_decodes_string_set_members(custom_context: bool) -> None:
    ctx = z3.Context() if custom_context else None
    items = z3.EmptySet(string_sort(ctx))
    for text in ["AB", "\U0010ffff"]:
        items = z3.SetAdd(items, string_val(text, ctx))
    assert _render(items) == {"AB", "\U0010ffff"}


def test_model_decodes_row_fields_inside_query_array() -> None:
    row = z3.Datatype("QueryRow")
    row.declare("mk_queryrow", ("text", string_sort()))
    row_sort = row.create()
    text = "\ud800\U00030000\U0010ffff"
    rows = z3.Store(
        z3.K(z3.IntSort(), row_sort.mk_queryrow(string_val(""))),
        0,
        row_sort.mk_queryrow(string_val(text)),
    )
    assert _render(rows) == {0: f"mk_queryrow({text!r})"}


def test_model_preserves_nonstring_primitives_and_collections() -> None:
    assert _render(z3.RealVal("3/2")) == 1.5
    assert _render(z3.FPVal(-2.5, z3.Float64())) == -2.5
    assert _render(z3.BoolVal(True)) is True
    assert _render(z3.Concat(z3.Unit(z3.IntVal(65)), z3.Unit(z3.IntVal(66)))) == [
        65,
        66,
    ]
    assert _render(z3.Store(z3.K(z3.IntSort(), z3.IntVal(0)), 1, 2)) == {1: 2}
    assert _render(z3.SetAdd(z3.EmptySet(z3.IntSort()), z3.IntVal(1))) == {1}


def test_invalid_internal_string_in_a_container_remains_printable() -> None:
    invalid = z3.Unit(z3.BitVecVal(0x110000, 21))
    assert _render(z3.Unit(invalid)) == [str(invalid)]


def _query_model(length: int, *, constant: bool) -> z3.ModelRef:
    """A model of a ``list[Court]`` query result, as the prover encodes it."""
    court = z3.Datatype("cases.Court#0")
    court.declare("mk_court", ("name", string_sort()), ("cost", z3.IntSort()))
    court_sort = court.create()
    rows = z3.Array("courts_result_0", z3.IntSort(), court_sort)
    solver = z3.Solver()
    solver.add(z3.Int("courts_result_0_len") == length)
    if constant:
        row = court_sort.mk_court(string_val("a"), z3.IntVal(31))
        solver.add(rows == z3.K(z3.IntSort(), row))
    else:
        for i in range(length):
            row = court_sort.mk_court(string_val(f"c{i}"), z3.IntVal(10 * i))
            solver.add(rows[i] == row)
    solver.add(z3.FreshInt("loop_idx") == 3)
    assert solver.check() == z3.sat
    return solver.model()


def test_query_result_renders_as_its_rows() -> None:
    """A constant array used to print as ``{}``, dropping every row."""
    rendered = str(Model(_query_model(2, constant=True)))
    assert rendered == (
        "courts_result_0=[Court(name='a', cost=31), Court(name='a', cost=31)]"
    )


def test_query_rows_are_read_up_to_the_length() -> None:
    rendered = dict(Model(_query_model(3, constant=False)))
    rows = rendered["courts_result_0"]
    assert isinstance(rows, list)
    assert [repr(row) for row in rows] == [
        "Court(name='c0', cost=0)",
        "Court(name='c1', cost=10)",
        "Court(name='c2', cost=20)",
    ]
    # The length is shown by the row count; fresh solver symbols are hidden.
    assert set(rendered) == {"courts_result_0"}


def test_long_query_results_are_truncated() -> None:
    rows = dict(Model(_query_model(MAX_ROWS_SHOWN + 5, constant=True)))[
        "courts_result_0"
    ]
    assert isinstance(rows, list)
    assert len(rows) == MAX_ROWS_SHOWN + 1
    assert isinstance(rows[-1], MoreRows)
    # The count stays visible although ``courts_result_0_len`` is hidden.
    assert repr(rows).endswith(f", ... ({MAX_ROWS_SHOWN + 5} rows)]")


def _court_rows() -> tuple[z3.ArithRef, z3.BoolRef]:
    """A query length, and a constraint that puts the rows in the model."""
    court = z3.Datatype("cases.Court#1")
    court.declare("mk_court", ("cost", z3.IntSort()))
    court_sort = court.create()
    rows = z3.Array("courts_result_0", z3.IntSort(), court_sort)
    return z3.Int("courts_result_0_len"), court_sort.cost(rows[0]) == 5


def test_fewest_rows_prefers_the_smallest_counterexample() -> None:
    """Any model of a failed obligation is a counterexample; show a small one."""
    n, rows_known = _court_rows()
    solver = z3.Solver()
    solver.add(n >= 2, n <= 20, rows_known)
    model_solver = z3.Solver()
    model_solver.add(n == 11, rows_known)
    assert model_solver.check() == z3.sat
    smaller = _fewest_rows(solver, model_solver.model())
    assert smaller.eval(n).as_long() == 2


def test_fewest_rows_is_skipped_once_the_budget_is_spent() -> None:
    """Shrinking is optional; it must not turn a FAIL into a deadline."""
    n, rows_known = _court_rows()
    solver = z3.Solver()
    solver.add(n >= 2, n <= 20, n == 11, rows_known)
    assert solver.check() == z3.sat
    model = solver.model()
    with proof.monitoring(proof.Monitor(time.process_time() - 1, lambda _: None)):
        assert _fewest_rows(solver, model) is model


def test_dict_argument_beside_a_len_name_keeps_the_generic_rendering() -> None:
    items = z3.Array("items", z3.IntSort(), z3.IntSort())
    solver = z3.Solver()
    solver.add(items == z3.Store(z3.K(z3.IntSort(), z3.IntVal(0)), 1, 2))
    solver.add(z3.Int("items_len") == -3)
    assert solver.check() == z3.sat
    assert dict(Model(solver.model())) == {"items": {1: 2}, "items_len": -3}
    assert query_lengths(solver.model()) == []


def test_failed_proof_shows_the_fewest_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the prover's own encoding, FAIL kept, rows shown, two of them."""
    # Each shrink try is wall-clock bounded; under ``pytest -n auto`` a loaded
    # worker could time out short of two rows, so give it room here.
    monkeypatch.setattr(theorem, "FEWEST_ROWS_TIMEOUT_MS", 10_000)
    root = tmp_path / "courts"
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "effects.py").write_text(
        "import clauz3\n\n\n"
        "class Court(clauz3.Row):\n    name: str\n    cost: int\n\n\n"
        "@clauz3.trusted\n@clauz3.ensures(lambda result: len(result) <= 10)\n"
        "def courts() -> list[Court]:\n    return []\n\n\n"
        "@clauz3.trusted\ndef book(name: str) -> None:\n    pass\n"
    )
    (root / "contracts.py").write_text(
        "from clauz3.spec import contract, effect\n\n\n"
        "@contract\ndef at_most(n: int):\n"
        '    return effect("book").count() <= n\n'
    )
    program = (
        "import clauz3\n"
        "from courts.effects import courts, book\n"
        "from courts import contracts as rules\n"
        "@clauz3.guarantee(rules.at_most(1))\n"
        "def main() -> None:\n"
        "    for c in courts():\n"
        "        if c.cost <= 30:\n"
        "            book(c.name)\n"
    )
    (result,) = prove_text(program, trusted_roots=[root], import_paths=[tmp_path])
    assert result.proof.conclusion is Conclusion.FAIL, result.proof
    assert result.proof.example is not None
    shown = dict(result.proof.example)
    (rows,) = shown.values()
    assert isinstance(rows, list)
    assert [type(row).__name__ for row in rows] == ["RowView", "RowView"]
    rendered = str(result.proof.example)
    assert rendered.startswith("courts_result_") and "=[Court(name=" in rendered
    assert "_len" not in rendered and "!" not in rendered


def test_a_model_of_only_hidden_symbols_is_falsy() -> None:
    """So a failure doesn't print ``Example: .``."""
    solver = z3.Solver()
    solver.add(z3.FreshInt("loop_idx") == 3)
    assert solver.check() == z3.sat
    model = Model(solver.model())
    assert not model
    assert str(model) == ""


def test_same_named_scalar_and_query_result_are_both_shown() -> None:
    """Two libraries' ``search`` can mint a scalar and a query ``search_result_0``."""
    model = _query_model(2, constant=True)
    solver = z3.Solver()
    for decl in model.decls():
        if decl.arity() == 0:
            solver.add(decl() == model[decl])
    solver.add(z3.Int("courts_result_0") == 4)
    assert solver.check() == z3.sat
    shown = list(Model(solver.model()))
    assert ("courts_result_0", 4) in shown
    # Rendering sorts by name, so the two equal names never compare values.
    assert "courts_result_0=4" in str(Model(solver.model()))
    (rows,) = [value for name, value in shown if isinstance(value, list)]
    assert [repr(row) for row in rows] == ["Court(name='a', cost=31)"] * 2
