"""Guarantees over the fields of row-typed arguments, and trusted row returns.

A trusted function may return a bare ``clauz3.Row``; the prover treats the
result as a fresh row constrained only by the function's ``ensures``. A
relation lambda may project a field of a row-typed fact field
(``e.value.kind``), which is the row datatype's field selector, the same term
the program's ``value.kind`` and the producer's ``ensures`` denote. A sealed
row may be constructed only by trusted code, so a field fixed by a trusted
``ensures`` says where the value came from.
"""

from __future__ import annotations

import inspect
import re
import textwrap
from pathlib import Path
from typing import Any

import pytest
import z3
from _pytest.capture import CaptureFixture

import clauz3
from clauz3._vendor.deal_solver import Conclusion
from clauz3._vendor.deal_solver._domains import value_domain
from clauz3._vendor.deal_solver._proxies._row import RowSort, z3_datatype_for_row
from clauz3._vendor.deal_solver._strings import string_sort
from clauz3.cli import main as cli_main
from clauz3.differential import check_source
from clauz3.differential_contracts import ContractEvaluationError, check_contract
from clauz3.events import Event, performs
from clauz3.imports_policy import build_policy
from clauz3.interp import UnsupportedNode, execute
from clauz3.prover import prove_text
from clauz3.row import is_sealed

ROOT = Path(__file__).resolve().parents[1]
DATAGATE = ROOT / "examples/datagate"
DATAGATE_TRUSTED = DATAGATE / "cz3tools/datagate/trusted"

SCHEMAS = """
import clauz3


class Secret(clauz3.Row, sealed=True):
    kind: str
    owner: str


class Public(clauz3.Row, sealed=True):
    kind: str
    owner: str
    k: int


class Open(clauz3.Row):
    kind: str
    owner: str
    k: int


class Item(clauz3.Row):
    owner: str
"""

EVENTS = """
from clauz3.events import Event
from {pkg}.schemas import Public


class Egress(Event):
    dest: str
    value: Public
"""

EFFECTS = """
from typing import Optional

import clauz3
from clauz3.events import performs
from {pkg} import schemas
from {pkg}.events import Egress
from {pkg}.schemas import Item, Open, Public, Secret


@clauz3.trusted
@clauz3.mock
def items() -> list[Item]:
    return []


@clauz3.ensures(lambda owner, result: result.kind == "secret")
@clauz3.ensures(lambda owner, result: result.owner == owner)
@clauz3.trusted
@clauz3.mock
def read(owner: str) -> Secret:
    return Secret(kind="secret", owner=owner)


@clauz3.ensures(lambda data, k, result: result.kind == "public")
@clauz3.ensures(lambda data, k, result: result.k == k)
@clauz3.ensures(lambda data, k, result: result.owner == data.owner)
@clauz3.trusted
@clauz3.mock
def publish(data: Secret, k: int) -> Public:
    return Public(kind="public", owner=data.owner, k=k)


@clauz3.ensures(lambda owner, result: result.kind == "secret")
@clauz3.ensures(lambda owner, result: result.owner == owner)
@clauz3.ensures(lambda owner, result: result.k == 99)
@clauz3.trusted
@clauz3.mock
def leak(owner: str) -> Public:
    return Public(kind="secret", owner=owner, k=99)


@clauz3.trusted
@clauz3.mock
def anything() -> Public:
    return Public(kind="secret", owner="", k=0)


@clauz3.trusted
@clauz3.mock
def unsealed(k: int) -> Open:
    return Open(kind="public", owner="", k=k)


@clauz3.trusted
@clauz3.mock
@performs(lambda dest, value: Egress(dest=dest, value=value))
def send(dest: str, value: Public) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def store(dest: str, value: Public) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def archive(row: clauz3.Row) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def send_union(dest: str, value: Public | None = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def send_optional(dest: str, value: Optional[Public] = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def send_postponed(dest: str, value: "Public | None" = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def send_dotted(dest: str, value: "schemas.Public") -> None:
    pass


@clauz3.trusted
@clauz3.mock
def send_forward(dest: str, value: Optional["Public"] = None) -> None:
    pass
"""

CONTRACTS = """
from clauz3.spec import ContractSpec, contract, effect
from {pkg}.effects import store
from {pkg}.events import Egress

Store = effect(store)


@contract
def public_only() -> ContractSpec:
    return Egress.all(lambda e: e.value.kind == "public")


@contract
def min_k(k: int) -> ContractSpec:
    return Egress.all(lambda e: e.value.k >= k)


@contract
def owners_once() -> ContractSpec:
    return Egress.distinct(lambda e: e.value.owner)


@contract
def at_most_of(owner: str, n: int) -> ContractSpec:
    return Egress.where(lambda e: e.value.owner == owner).count() <= n


@contract
def k_budget(n: int) -> ContractSpec:
    return Egress.sum(lambda e: e.value.k) <= n


@contract
def never_of(owner: str) -> ContractSpec:
    return Egress.where(lambda e: e.value.owner == owner).empty()


@contract
def public_where_owner(owner: str) -> ContractSpec:
    return Egress.where(lambda e: e.value.owner == owner).all(
        lambda e: e.value.kind == "public"
    )


@contract
def stored_public_only() -> ContractSpec:
    return Store.all(lambda s: s.value.kind == "public")


@contract
def stored_and_sent_share_owner() -> ContractSpec:
    return Store.where(lambda s: s.dest == "archive").shares_value(
        Egress.where(lambda e: e.dest == "pi"), lambda f: f.value.owner
    )


@contract
def reads_missing_field() -> ContractSpec:
    return Egress.all(lambda e: e.value.missing == "x")
"""


def _write_layer(tmp_path: Path, **overrides: str) -> str:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir()
    (package / "__init__.py").write_text("")
    sources = {
        "schemas": SCHEMAS,
        "events": EVENTS,
        "effects": EFFECTS,
        "contracts": CONTRACTS,
        **overrides,
    }
    for name, source in sources.items():
        (package / f"{name}.py").write_text(textwrap.dedent(source.format(pkg=pkg)))
    return pkg


def _prove(tmp_path: Path, body: str, guarantee: str) -> Conclusion:
    pkg = _write_layer(tmp_path)
    program = f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import (
    anything, items, leak, publish, read, send, store, unsealed
)
from {pkg}.schemas import Open, Public


@clauz3.guarantee(contracts.{guarantee})
def main() -> None:
{textwrap.indent(textwrap.dedent(body), "    ")}
"""
    results = prove_text(
        program,
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert len(results) == 1
    return results[0].proof.conclusion


@pytest.mark.parametrize(
    ("body", "guarantee", "expected"),
    [
        # all: the release function's ensures fix the egressed row's kind.
        ('send("pi", publish(read("a"), 11))', "public_only()", Conclusion.OK),
        # A Public row whose ensures say it is secret: a counterexample.
        ('send("pi", leak("a"))', "public_only()", Conclusion.FAIL),
        # A row of another schema is refused at the trusted boundary.
        ('send("pi", read("a"))', "public_only()", Conclusion.SKIP),
        ('send("pi", read("a"))', "min_k(11)", Conclusion.SKIP),
        # Without an ensures the returned row's fields are unconstrained.
        ('send("pi", anything())', "public_only()", Conclusion.FAIL),
        ('send("pi", publish(read("a"), 11))', "min_k(11)", Conclusion.OK),
        ('send("pi", publish(read("a"), 5))', "min_k(11)", Conclusion.FAIL),
        # The program's own branch on a field is the same term as the guarantee's.
        (
            'v = anything()\nif v.kind == "public":\n    send("pi", v)',
            "public_only()",
            Conclusion.OK,
        ),
        (
            'v = anything()\nif v.k >= 11:\n    send("pi", v)',
            "min_k(11)",
            Conclusion.OK,
        ),
        # distinct, where/count, sum, where/empty, where/all.
        (
            'send("pi", publish(read("a"), 11))\nsend("pi", publish(read("b"), 11))',
            "owners_once()",
            Conclusion.OK,
        ),
        (
            'd = read("a")\nsend("pi", publish(d, 11))\nsend("x", publish(d, 12))',
            "owners_once()",
            Conclusion.FAIL,
        ),
        (
            'send("pi", publish(read("a"), 11))\nsend("pi", publish(read("b"), 11))',
            'at_most_of("a", 1)',
            Conclusion.OK,
        ),
        (
            'send("pi", publish(read("a"), 11))\nsend("pi", publish(read("a"), 11))',
            'at_most_of("a", 1)',
            Conclusion.FAIL,
        ),
        (
            'send("pi", publish(read("a"), 11))\nsend("pi", publish(read("b"), 19))',
            "k_budget(30)",
            Conclusion.OK,
        ),
        (
            'send("pi", publish(read("a"), 11))\nsend("pi", publish(read("b"), 20))',
            "k_budget(30)",
            Conclusion.FAIL,
        ),
        ('send("pi", publish(read("a"), 11))', 'never_of("b")', Conclusion.OK),
        ('send("pi", publish(read("b"), 11))', 'never_of("b")', Conclusion.FAIL),
        ('send("pi", leak("a"))', 'public_where_owner("a")', Conclusion.FAIL),
        ('send("pi", leak("b"))', 'public_where_owner("a")', Conclusion.OK),
        # Function relations (effect(...)) read row fields the same way.
        ('store("x", publish(read("a"), 11))', "stored_public_only()", Conclusion.OK),
        ('store("x", leak("a"))', "stored_public_only()", Conclusion.FAIL),
        ('store("x", read("a"))', "stored_public_only()", Conclusion.SKIP),
        # A join keyed on a row field.
        (
            'd = read("a")\nstore("archive", publish(d, 11))\n'
            'send("pi", publish(d, 11))',
            "stored_and_sent_share_owner()",
            Conclusion.OK,
        ),
        (
            'store("archive", publish(read("a"), 11))\n'
            'send("pi", publish(read("b"), 11))',
            "stored_and_sent_share_owner()",
            Conclusion.FAIL,
        ),
        # Bare row returns inside a loop: one fresh row per iteration.
        (
            'for item in items():\n    send("pi", publish(read(item.owner), 11))',
            "public_only()",
            Conclusion.OK,
        ),
        (
            'for item in items():\n    send("pi", leak(item.owner))',
            "public_only()",
            Conclusion.FAIL,
        ),
        (
            'for item in items():\n    send("pi", anything())',
            "public_only()",
            Conclusion.FAIL,
        ),
        # A field the value's schema lacks is refused, never guessed.
        (
            'send("pi", publish(read("a"), 11))',
            "reads_missing_field()",
            Conclusion.SKIP,
        ),
        # A sealed row may not be constructed by the program.
        (
            'send("pi", Public(kind="public", owner="a", k=11))',
            "public_only()",
            Conclusion.SKIP,
        ),
        # Nor stood in for by an unsealed look-alike of another schema.
        (
            'send("pi", Open(kind="public", owner="a", k=11))',
            "public_only()",
            Conclusion.SKIP,
        ),
    ],
)
def test_guarantees_over_row_fields(
    tmp_path: Path, body: str, guarantee: str, expected: Conclusion
) -> None:
    assert _prove(tmp_path, body, guarantee) == expected


def test_an_unsealed_row_return_is_constrained_by_its_fields(tmp_path: Path) -> None:
    """An unsealed schema may also be returned bare; construction stays allowed."""

    body = 'v = unsealed(3)\nw = Open(kind="x", owner="y", k=v.k)\nassert w.k == v.k'
    assert _prove(tmp_path, body, "public_only()") == Conclusion.OK


def _program(pkg: str, prelude: str, body: str) -> str:
    return f"""
import clauz3
from {pkg} import contracts
from {pkg}.effects import publish, read, send
{prelude}

@clauz3.guarantee(contracts.public_only())
@clauz3.guarantee(contracts.min_k(11))
def main() -> None:
{textwrap.indent(body, "    ")}
"""


LOOK_ALIKE = """
class Laundered(clauz3.Row):
    kind: str
    owner: str
    k: int
"""

PROGRAM_SEALED = """
class Mine(clauz3.Row, sealed=True):
    kind: str
"""


@pytest.mark.parametrize(
    ("prelude", "body", "message"),
    [
        # The review's bypass: a program-declared schema with the same fields.
        (
            LOOK_ALIKE,
            'send("pi", Laundered(kind="public", owner="a", k=11))',
            "requires a Public row, not Laundered",
        ),
        ("", 'send("pi", read("a"))', "requires a Public row, not Secret"),
        (PROGRAM_SEALED, 'print(Mine(kind="x"))', "a program may not declare one"),
    ],
)
def test_the_prover_refuses_rows_that_are_not_the_parameters_schema(
    tmp_path: Path, prelude: str, body: str, message: str
) -> None:
    pkg = _write_layer(tmp_path)
    results = prove_text(
        _program(pkg, prelude, body),
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert results[0].proof.conclusion is Conclusion.SKIP
    assert message in str(results[0].proof.error)


@pytest.mark.parametrize(
    ("prelude", "body", "message"),
    [
        (
            LOOK_ALIKE,
            'send("pi", Laundered(kind="public", owner="a", k=11))',
            "requires a Public row, not Laundered",
        ),
        ("", 'send("pi", read("a"))', "requires a Public row, not Secret"),
        (PROGRAM_SEALED, 'print(Mine(kind="x"))', "class keywords"),
    ],
)
def test_the_interpreter_refuses_rows_that_are_not_the_parameters_schema(
    tmp_path: Path, prelude: str, body: str, message: str
) -> None:
    pkg = _write_layer(tmp_path)
    policy = build_policy(trusted_roots=[tmp_path / pkg], import_roots=[tmp_path])
    with pytest.raises(UnsupportedNode, match=re.escape(message)):
        execute(
            _program(pkg, prelude, body),
            source_name="p.py",
            policy=policy,
            import_roots=[tmp_path],
        )


BOUNDARY_CALLS = [
    "send_union",
    "send_optional",
    "send_postponed",
    "send_dotted",
    "send_forward",
]


@pytest.mark.parametrize("call", BOUNDARY_CALLS)
def test_row_unions_and_postponed_annotations_are_checked(
    tmp_path: Path, call: str
) -> None:
    """``Public | None``, ``Optional[Public]`` and strings name ``Public`` too."""
    pkg = _write_layer(tmp_path)
    prelude = f"from {pkg}.effects import {call}\n" + LOOK_ALIKE
    real = prove_text(
        _program(pkg, prelude, f'{call}("pi", publish(read("a"), 11))'),
        source_name="<p>",
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
    )
    assert real[0].proof.conclusion is Conclusion.OK, real[0].proof
    fake = _program(
        pkg, prelude, f'{call}("pi", Laundered(kind="public", owner="a", k=11))'
    )
    refused = prove_text(
        fake, source_name="<p>", trusted_roots=[tmp_path / pkg], import_paths=[tmp_path]
    )
    assert refused[0].proof.conclusion is Conclusion.SKIP
    assert "requires a Public row, not Laundered" in str(refused[0].proof.error)
    policy = build_policy(trusted_roots=[tmp_path / pkg], import_roots=[tmp_path])
    with pytest.raises(UnsupportedNode, match="requires a Public row, not Laundered"):
        execute(fake, source_name="p.py", policy=policy, import_roots=[tmp_path])
    # The real row runs.
    execute(
        _program(pkg, prelude, f'{call}("pi", publish(read("a"), 11))'),
        source_name="p.py",
        policy=policy,
        import_roots=[tmp_path],
    )


def test_a_parameter_typed_row_itself_accepts_any_row(tmp_path: Path) -> None:
    """``clauz3.Row`` names no schema: both engines accept any row (review on #96)."""
    pkg = _write_layer(tmp_path)
    prelude = f"from {pkg}.effects import archive\n"
    source = _program(pkg, prelude, 'archive(publish(read("a"), 11))')
    results = prove_text(
        source,
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
        source_name="<p>",
    )
    assert results[0].proof.conclusion is Conclusion.OK, results[0].proof
    policy = build_policy(trusted_roots=[tmp_path / pkg], import_roots=[tmp_path])
    execute(source, source_name="p.py", policy=policy, import_roots=[tmp_path])


def test_sealing_is_declared_per_class() -> None:
    class Sealed(clauz3.Row, sealed=True):
        x: str

    class Plain(clauz3.Row):
        x: str

    assert is_sealed(Sealed)
    assert not is_sealed(Plain)
    assert not is_sealed(clauz3.Row)
    # Trusted code constructs sealed rows with ordinary Python.
    assert Sealed(x="a").x == "a"


def test_the_interpreter_refuses_to_construct_a_sealed_row(tmp_path: Path) -> None:
    pkg = _write_layer(tmp_path)
    source = f"""
from {pkg}.schemas import Public


def main() -> None:
    print(Public(kind="public", owner="a", k=11))
"""
    policy = build_policy(trusted_roots=[tmp_path / pkg], import_roots=[tmp_path])
    with pytest.raises(UnsupportedNode, match="sealed Row"):
        execute(source, source_name="p.py", policy=policy, import_roots=[tmp_path])


def test_the_interpreter_runs_a_bare_row_return(capsys: CaptureFixture[str]) -> None:
    source = (DATAGATE / "cases/release_then_send_pass.py").read_text()
    policy = build_policy(trusted_roots=[DATAGATE_TRUSTED], import_roots=[DATAGATE])
    execute(source, source_name="case.py", policy=policy, import_roots=[DATAGATE])
    assert "SENT SYN-A to pi@example.org" in capsys.readouterr().out


class Box(clauz3.Row):
    kind: str


class Sent(Event):
    to: str
    value: Box


def ship(to: str, value: Box) -> None:
    pass


performs(lambda to, value: Sent(to, value))(ship)
SHIP = f"{__name__}.ship"


def test_the_concrete_oracle_reads_row_fields() -> None:
    signatures = {SHIP: inspect.signature(ship)}
    spec = Sent.all(lambda e: e.value.kind == "public")
    assert check_contract(spec, [(SHIP, ("pi", Box(kind="public")), {})], signatures)
    assert not check_contract(
        spec, [(SHIP, ("pi", Box(kind="secret")), {})], signatures
    )


@pytest.mark.parametrize(
    "predicate",
    [
        lambda e: e.value.kind.upper == "x",
        lambda e: e.value.__class__ == "x",
        lambda e: e.to.real == 1,
    ],
)
def test_the_concrete_oracle_reads_only_one_row_level(predicate: Any) -> None:
    signatures = {SHIP: inspect.signature(ship)}
    with pytest.raises(ContractEvaluationError):
        check_contract(
            Sent.all(predicate), [(SHIP, ("pi", Box(kind="x")), {})], signatures
        )


@pytest.mark.parametrize(
    ("case", "status", "message"),
    [
        ("release_then_send_pass.py", 0, "main: proved!"),
        ("send_sensitive_fail.py", 1, "main: failed guarantee. Example:"),
    ],
)
def test_cli_proves_the_datagate_cases(
    capsys: CaptureFixture[str], case: str, status: int, message: str
) -> None:
    result = cli_main(
        [
            "prove",
            str(DATAGATE / "cases" / case),
            "--trusted-root",
            str(DATAGATE_TRUSTED),
            "--import-root",
            str(DATAGATE),
        ]
    )
    assert result == status
    assert message in capsys.readouterr().out


class Pair(clauz3.Row):
    left: str
    right: str
    n: int


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [([0x41], [0x10FFFF], z3.sat), ([0x41], [0x110000], z3.unsat), ([], [], z3.sat)],
)
def test_one_quantifier_bounds_every_text_field(
    left: list[int], right: list[int], expected: z3.CheckSatResult
) -> None:
    """A row's Unicode domain shares one bound index across its ``str`` fields."""
    datatype = z3_datatype_for_row(Pair)

    def text(points: list[int]) -> z3.SeqRef:
        units = [z3.Unit(z3.BitVecVal(p, 21)) for p in points]
        if not units:
            return z3.Empty(string_sort())
        return units[0] if len(units) == 1 else z3.Concat(*units)

    row = datatype.constructor(0)(text(left), text(right), z3.IntVal(0))
    domain = value_domain(RowSort(schema=Pair, expr=row))
    assert z3.is_quantifier(domain)
    solver = z3.Solver()
    solver.add(domain)
    assert solver.check() == expected


def test_the_interpreter_resolves_postponed_row_annotations() -> None:
    """This module postpones annotations, so ``ship``'s ``value`` is ``"Box"``."""
    from clauz3.interp.interpreter import _row_schemas

    annotation = inspect.signature(ship).parameters["value"].annotation
    assert annotation == "Box"
    assert _row_schemas(annotation, ship) == ([Box], False, False)
    assert _row_schemas("Box | None", ship) == ([Box], True, False)
    assert _row_schemas("str", ship) == ([], False, False)
    assert _row_schemas(clauz3.Row, ship) == ([], False, False)
    assert _row_schemas("Optional[Phantom]", ship) == ([], True, True)


@pytest.mark.parametrize(
    "case",
    ["release_then_send_pass.py", "loop_release_pass.py", "two_datasets_pass.py"],
)
def test_differential_runs_bare_row_returns(case: str) -> None:
    """Generated models replay through the interpreter, loops included."""
    report = check_source(
        (DATAGATE / "cases" / case).read_text(),
        source_name=case,
        import_roots=[DATAGATE],
        trusted_roots=[DATAGATE_TRUSTED],
        runs=4,
    )
    assert report.ok, report
    assert report.runs


GHOST = """
from __future__ import annotations

from typing import TYPE_CHECKING, Optional, Union

import clauz3

if TYPE_CHECKING:
    import no_such_module_anywhere as phantoms
    from no_such_module_anywhere import Phantom

    from {pkg}.schemas import Public as GuardedPublic
else:
    from {pkg}.schemas import Public as EitherPublic


@clauz3.trusted
@clauz3.mock
def haunt(value: Phantom) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def haunt_optional(value: Optional[Phantom] = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def haunt_union(value: Phantom | None = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def haunt_typing_union(value: Union[Phantom, None] = None) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def haunt_quoted(value: "Phantom") -> None:
    pass


@clauz3.trusted
@clauz3.mock
def haunt_dotted(value: phantoms.Phantom) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def unbound(value: Nowhere) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def builtin(value: str) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def guarded(value: GuardedPublic) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def either(value: EitherPublic) -> None:
    pass


@clauz3.trusted
@clauz3.mock
def garbled(value: "Public |") -> None:
    pass
"""


@pytest.mark.parametrize(
    ("call", "argument", "message"),
    [
        # Review on #96: an unresolvable annotation takes a non-row as before,
        ("haunt", '"x"', None),
        # but a row argument to it is refused rather than let through,
        ("haunt", 'publish(read("a"), 11)', "cannot be resolved"),
        # also when the unresolvable name sits inside Optional, a union, a
        # quoted string or a dotted name (review on #98),
        ("haunt_optional", 'publish(read("a"), 11)', "cannot be resolved"),
        ("haunt_union", 'publish(read("a"), 11)', "cannot be resolved"),
        ("haunt_typing_union", 'publish(read("a"), 11)', "cannot be resolved"),
        ("haunt_quoted", 'publish(read("a"), 11)', "cannot be resolved"),
        ("haunt_dotted", 'publish(read("a"), 11)', "cannot be resolved"),
        ("haunt_optional", '"x"', None),
        # and an unbound name behaves the same way in both engines.
        ("unbound", 'publish(read("a"), 11)', "cannot be resolved"),
        ("unbound", '"x"', None),
        # A builtin annotation resolves: a row passed to it is not refused.
        ("builtin", 'publish(read("a"), 11)', None),
        # A real schema imported only under TYPE_CHECKING is invisible at run
        # time, so both engines refuse a row even of that schema (review on
        # #98: the prover used to accept it and the interpreter refuse it),
        ("guarded", 'publish(read("a"), 11)', "cannot be resolved"),
        # while an import in the ``else`` branch runs and is checked normally.
        ("either", 'publish(read("a"), 11)', None),
        # and an unparsable annotation refuses instead of crashing.
        ("garbled", 'publish(read("a"), 11)', "annotation"),
    ],
)
def test_unresolvable_parameter_annotations_fail_closed_in_both_engines(
    tmp_path: Path, call: str, argument: str, message: str | None
) -> None:
    pkg = _write_layer(tmp_path)
    (tmp_path / pkg / "ghost.py").write_text(GHOST.replace("{pkg}", pkg))
    source = _program(pkg, f"from {pkg}.ghost import {call}\n", f"{call}({argument})")
    proof = prove_text(
        source,
        trusted_roots=[tmp_path / pkg],
        import_paths=[tmp_path],
        source_name="<p>",
    )[0].proof
    policy = build_policy(trusted_roots=[tmp_path / pkg], import_roots=[tmp_path])
    if message is None:
        assert proof.conclusion is Conclusion.OK, proof
        execute(source, source_name="p.py", policy=policy, import_roots=[tmp_path])
        return
    assert proof.conclusion is Conclusion.SKIP, proof
    assert message in str(proof.error)
    with pytest.raises(UnsupportedNode, match=message):
        execute(source, source_name="p.py", policy=policy, import_roots=[tmp_path])
