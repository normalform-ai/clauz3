"""Unicode domains are checked lazily, without changing any conclusion.

The theorem first solves without the generated domains of fresh strings,
rows and query results, then keeps a model only if decoding it shows every
bounded string is valid Unicode. Otherwise it runs the complete check. These
tests pin both directions: a proof that needs the domain still proves, and a
counterexample never carries an invalid code point.
"""

from __future__ import annotations

import doctest
import textwrap
from pathlib import Path

import pytest
import z3

import clauz3
from clauz3._vendor.deal_solver import Conclusion, Proof
from clauz3._vendor.deal_solver._domains import _code_points_valid, lazy_domain_holds
from clauz3._vendor.deal_solver._proxies._row import (
    QueryResultSort,
    RowSort,
    z3_datatype_for_row,
)
from clauz3._vendor.deal_solver._strings import string_sort, string_val
from clauz3._vendor.deal_solver._theorem import Constraint, Theorem
from clauz3.prover import prove_text

EFFECTS = """
import clauz3
from clauz3.events import performs
from {pkg}.events import Out


class Rec(clauz3.Row):
    kind: str
    text: str


@clauz3.ensures(lambda result: len(result) == 1)
@clauz3.trusted
@clauz3.mock
def one() -> str:
    return "a"


@clauz3.ensures(lambda result: result.kind == "released")
@clauz3.ensures(lambda result: result.text == "t")
@clauz3.trusted
@clauz3.mock
def rec() -> Rec:
    return Rec(kind="released", text="")


@clauz3.trusted
@clauz3.mock
def items() -> list[Rec]:
    return []


@clauz3.trusted
@clauz3.mock
@performs(lambda value: Out(value=value))
def send(value: str) -> None:
    pass
"""

EVENTS = """
from clauz3.events import Event


class Out(Event):
    value: str
"""

CONTRACTS = """
from clauz3.spec import ContractSpec, contract
from {pkg}.events import Out


@contract
def only(value: str) -> ContractSpec:
    return Out.all(lambda e: e.value == value)
"""


def _prove(tmp_path: Path, body: str, guarantee: str = "") -> Proof:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    for name, source in {
        "effects": EFFECTS,
        "events": EVENTS,
        "contracts": CONTRACTS,
    }.items():
        (package / f"{name}.py").write_text(textwrap.dedent(source.format(pkg=pkg)))
    decorator = f"@clauz3.guarantee(contracts.{guarantee})\n" if guarantee else ""
    program = (
        f"import clauz3\nfrom {pkg} import contracts\n"
        f"from {pkg}.effects import items, one, rec, send\n\n"
        f"{decorator}def main() -> None:\n"
        + textwrap.indent(textwrap.dedent(body), "    ")
    )
    results = prove_text(
        program, trusted_roots=[package], import_paths=[tmp_path], source_name="<p>"
    )
    return results[0].proof


def test_a_proof_that_needs_the_domain_still_proves(tmp_path: Path) -> None:
    """Without the domain, ``c`` could be U+110000; the fallback rules it out."""
    proof = _prove(tmp_path, 'c = one()\nassert not (c > "\\U0010ffff")\n')
    assert proof.conclusion is Conclusion.OK, proof


def test_without_the_domain_it_would_fail(tmp_path: Path) -> None:
    """Control: the same claim about an unconstrained code point is refuted."""
    proof = _prove(tmp_path, 'c = one()\nassert not (c > "\\U0010fffe")\n')
    assert proof.conclusion is Conclusion.FAIL, proof


@pytest.mark.parametrize(
    "body",
    ["send(one())\n", "send(rec().text)\n", "r = rec()\nsend(r.kind + r.text)\n"],
)
def test_counterexamples_carry_valid_code_points(tmp_path: Path, body: str) -> None:
    proof = _prove(tmp_path, body, 'only("x")')
    assert proof.conclusion is Conclusion.FAIL, proof
    assert proof.example is not None
    model = proof.example._model
    for decl in model.decls():
        value = model[decl]
        if isinstance(value, z3.SeqRef):
            assert _code_points_valid(value), (decl, value)
        elif isinstance(value, z3.DatatypeRef):
            datatype = value.sort()
            for index in range(datatype.constructor(0).arity()):
                field = model.eval(datatype.accessor(0, index)(value))
                if isinstance(field, z3.SeqRef):
                    assert _code_points_valid(field), (decl, field)


class Pair(clauz3.Row):
    left: str
    n: int


def _model_of(*constraints: z3.BoolRef) -> z3.ModelRef:
    solver = z3.Solver()
    solver.add(*constraints)
    assert solver.check() == z3.sat
    return solver.model()


def test_lazy_domain_holds_reads_rows_and_query_results() -> None:
    datatype = z3_datatype_for_row(Pair)
    row = z3.Const("row", datatype)
    left = datatype.accessor(0, 0)
    bad = z3.Unit(z3.BitVecVal(0x110000, 21))
    good = _model_of(left(row) == string_val("ok"))
    assert lazy_domain_holds(RowSort(schema=Pair, expr=row), good)
    invalid = _model_of(left(row) == bad)
    assert not lazy_domain_holds(RowSort(schema=Pair, expr=row), invalid)

    array = z3.Const("rows", z3.ArraySort(z3.IntSort(), datatype))
    length = z3.Int("n")
    query = QueryResultSort(
        row_schema=Pair, array_expr=array, length_expr=length, source=("q", {})
    )
    # Row 1 is invalid but outside the length, so the domain does not bound it.
    model = _model_of(
        length == 1, left(array[0]) == string_val("a"), left(array[1]) == bad
    )
    assert lazy_domain_holds(query, model)
    model = _model_of(
        length == 2, left(array[0]) == string_val("a"), left(array[1]) == bad
    )
    assert not lazy_domain_holds(query, model)
    # Too many rows to decode: undecided, so the caller uses the solver.
    assert not lazy_domain_holds(query, _model_of(length == 10_000))
    assert string_sort() == left.range()


@pytest.fixture
def lazy_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], bool]]:
    """Record each ``_prove_lazily`` call: the lazy schemas, and if it decided."""
    calls: list[tuple[list[str], bool]] = []
    original = Theorem._prove_lazily

    def recording(self: Theorem, constraint: Constraint) -> Proof | None:
        proof = original(self, constraint)
        kinds = [type(domain.value).__name__ for domain in self._lazy_domains]
        calls.append((kinds, proof is not None))
        return proof

    monkeypatch.setattr(Theorem, "_prove_lazily", recording)
    return calls


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("send(rec().text)\n", Conclusion.FAIL),
        ('r = rec()\nif r.kind == "released":\n    send("x")\n', Conclusion.OK),
    ],
)
def test_top_level_row_domains_are_decided_without_the_quantifier(
    tmp_path: Path,
    lazy_calls: list[tuple[list[str], bool]],
    body: str,
    expected: Conclusion,
) -> None:
    """Load-bearing: the relaxed check, not the fallback, settles the guarantee.

    ``rec()``'s ensures fix both text fields to literals, so the relaxed model's
    strings are valid Unicode whatever model Z3 picks.
    """
    proof = _prove(tmp_path, body, 'only("x")')
    assert proof.conclusion is expected, proof
    assert lazy_calls, "no obligation went through the lazy check"
    kinds, decided = lazy_calls[-1]
    assert "RowSort" in kinds
    assert decided


@pytest.mark.parametrize(
    "body",
    [
        'if one() == "a":\n    send(rec().text)\n',
        "for item in items():\n    send(rec().text)\n",
    ],
)
def test_branch_and_loop_domains_stay_eager(
    tmp_path: Path, lazy_calls: list[tuple[list[str], bool]], body: str
) -> None:
    """A row domain added under a branch or loop is rewritten, so never lazy."""
    proof = _prove(tmp_path, body, 'only("x")')
    assert proof.conclusion is Conclusion.FAIL, proof
    assert all("RowSort" not in kinds for kinds, _ in lazy_calls)


def test_domains_doctests_run() -> None:
    from clauz3._vendor.deal_solver import _domains

    result = doctest.testmod(_domains)
    assert result.attempted > 0
    assert result.failed == 0


def test_query_result_domains_decide_a_counterexample(
    tmp_path: Path, lazy_calls: list[tuple[list[str], bool]]
) -> None:
    """A top-level query result's domain is lazy; the FAIL model is valid Unicode.

    Whether the relaxed model happens to be valid is Z3's choice, so this pins
    the outcome and the validity of the reported rows, and that the query
    result's domain went through the lazy check, not which check decided.
    """
    proof = _prove(
        tmp_path,
        "rows = items()\nif len(rows) > 0:\n    send(rows[0].text)\n",
        'only("x")',
    )
    assert proof.conclusion is Conclusion.FAIL, proof
    assert any("QueryResultSort" in kinds for kinds, _ in lazy_calls)
    assert proof.example is not None
    assert all(isinstance(value, (str, int, bool, list)) for _, value in proof.example)
