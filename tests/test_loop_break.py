"""``break`` in a for-loop over a trusted query result.

The loop runs up to its first breaking iteration (a Skolem ``stop`` index).
An effect whose condition implies the break happens at most once, at
``stop``, and is counted exactly; other effects in the loop keep the
per-iteration count, which is sound only for upper bounds, so lower bounds
over them are refused. See docs/explanation/symbolic-iteration.md.
"""

from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3._vendor.deal_solver._exceptions import UnsupportedError
from clauz3.imports_policy import build_policy
from clauz3.interp import execute
from clauz3.interp.errors import UnsupportedNode
from clauz3.prover import ProofResult, prove_text


@pytest.fixture
def layer(tmp_path: Path) -> Path:
    root = tmp_path / "venues"
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "effects.py").write_text("""import clauz3


class Venue(clauz3.Row):
    name: str
    deposit: int


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
def search() -> list[Venue]:
    return [Venue(name="a", deposit=80), Venue(name="b", deposit=40),
            Venue(name="c", deposit=10)]


@clauz3.trusted
@clauz3.ensures(lambda result: 1 <= len(result) and len(result) <= 5)
def some() -> list[Venue]:
    return [Venue(name="a", deposit=80)]


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 3)
def names() -> list[str]:
    return ["a", "b", "c"]


@clauz3.trusted
def book(name: str, deposit: int) -> None:
    print("book", name, deposit)


@clauz3.trusted
def note(name: str) -> None:
    print("note", name)


@clauz3.trusted
def slot(venue: Venue, day: str) -> str:
    return "19:00" if venue.deposit < 50 else ""


@clauz3.trusted
def is_open() -> bool:
    return True


@clauz3.trusted
def reserve(venue: Venue, time: str, deposit: int) -> None:
    print("reserve", venue.name, time, deposit)
""")
    (root / "contracts.py").write_text("""from clauz3.spec import contract, effect

Book = effect("book", "reserve")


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
def each_deposit_at_most(n: int):
    return Book.all(lambda b: b.deposit <= n)


@contract
def none():
    return Book.empty()


@contract
def distinct_deposits():
    return Book.distinct(lambda b: b.deposit)


@contract
def pricey_at_most(n: int):
    return Book.where(lambda b: b.deposit > 10).count() <= n


@contract
def pricey_at_least(n: int):
    return Book.where(lambda b: b.deposit > 10).count() >= n
""")
    return root


def source(body: str, guarantee: str = "rules.at_most(1)", helpers: str = "") -> str:
    return (
        "import clauz3\n"
        "from venues.effects import (search, some, names, book, note, slot, "
        "is_open, reserve, Venue)\n"
        "from venues import contracts as rules\n"
        f"{helpers}"
        f"@clauz3.guarantee({guarantee})\n"
        "def main() -> None:\n"
        + "\n".join("    " + line for line in body.splitlines())
        + "\n"
    )


def prove(layer: Path, program: str) -> ProofResult:
    (result,) = prove_text(program, trusted_roots=[layer], import_paths=[layer.parent])
    return result


FIRST_MATCH = (
    "for v in search():\n"
    "    if v.deposit <= 50:\n"
    "        book(v.name, v.deposit)\n"
    "        break"
)


# The figure's shape: the break condition reads a per-iteration trusted
# result (``slot``) and the effect takes the row itself.
HERO = (
    "for v in search():\n"
    '    s = slot(v, "sat")\n'
    '    if s != "" and v.deposit <= 50:\n'
    "        reserve(v, s, deposit=v.deposit)\n"
    "        break"
)
HERO_NO_BREAK = HERO.removesuffix("\n        break")
GUARDED = "if is_open():\n" + "\n".join("    " + line for line in HERO.splitlines())
GUARDED_NO_BREAK = GUARDED.removesuffix("\n            break")
TAKE = "def take(v: Venue) -> None:\n    book(v.name, v.deposit)\n"
HELPER = "for v in search():\n    if v.deposit <= 50:\n        take(v)\n        break"
HELPER_NO_BREAK = HELPER.removesuffix("\n        break")


@pytest.mark.parametrize(
    ("body", "guarantee", "helpers", "conclusion"),
    [
        (HERO, "rules.at_most(1)", "", Conclusion.OK),
        (HERO, "rules.each_deposit_at_most(50)", "", Conclusion.OK),
        (HERO, "rules.deposits_at_most(50)", "", Conclusion.OK),
        (HERO_NO_BREAK, "rules.at_most(1)", "", Conclusion.FAIL),
        # The loop sits under a branch, so its stop givens are merged as
        # ``Or(inactive, ...)``.
        (GUARDED, "rules.at_most(1)", "", Conclusion.OK),
        (GUARDED_NO_BREAK, "rules.at_most(1)", "", Conclusion.FAIL),
        # The effect is emitted by an ordinary helper, then the loop breaks.
        (HELPER, "rules.at_most(1)", TAKE, Conclusion.OK),
        (HELPER_NO_BREAK, "rules.at_most(1)", TAKE, Conclusion.FAIL),
        # A row-dependent sum off the break path: the source's length cap
        # bounds the trip count, so the linear relaxation applies.
        (
            "for v in search():\n"
            "    if 0 <= v.deposit and v.deposit <= 10:\n"
            "        book(v.name, v.deposit)\n"
            "    if v.deposit <= 5:\n"
            "        break",
            "rules.deposits_at_most(200)",
            "",
            Conclusion.OK,
        ),
    ],
)
def test_hero_guarded_and_helper_shapes(
    layer: Path, body: str, guarantee: str, helpers: str, conclusion: Conclusion
) -> None:
    result = prove(layer, source(body, guarantee, helpers))
    assert result.proof.conclusion is conclusion, result.proof


@pytest.mark.parametrize(
    ("body", "guarantee"),
    [
        # The hero shape: book the first acceptable venue and stop.
        (FIRST_MATCH, "rules.at_most(1)"),
        (FIRST_MATCH, "rules.each_deposit_at_most(50)"),
        (FIRST_MATCH, "rules.deposits_at_most(50)"),
        (
            "for v in search():\n    book(v.name, v.deposit)\n    break",
            "rules.at_most(1)",
        ),
        # Both arms book and break: still at most once.
        (
            "for v in search():\n    if v.deposit <= 50:\n"
            "        book(v.name, v.deposit)\n        break\n    else:\n"
            "        book(v.name, 0)\n        break",
            "rules.at_most(1)",
        ),
        # Effects off the break path keep the per-iteration upper bound.
        (
            "for v in search():\n    book(v.name, v.deposit)\n"
            "    if v.deposit <= 50:\n        break",
            "rules.at_most(20)",
        ),
        # At-stop counting is exact, so it supports a lower bound: some()
        # is never empty and the first iteration always books and breaks.
        (
            "for v in some():\n    book(v.name, v.deposit)\n    break",
            "rules.at_least(1)",
        ),
        # An inner loop under an outer loop that breaks once.
        (
            "for v in some():\n    for w in some():\n"
            "        book(w.name, 0)\n    break",
            "rules.at_most(5)",
        ),
        # A trusted string-list loop can break too.
        (
            'for n in names():\n    if n == "b":\n        book(n, 0)\n        break',
            "rules.at_most(1)",
        ),
        # The loop's facts end at the loop; effects after it still count.
        (FIRST_MATCH + '\nbook("late", 0)', "rules.at_most(2)"),
    ],
)
def test_break_proves(layer: Path, body: str, guarantee: str) -> None:
    result = prove(layer, source(body, guarantee))
    assert result.proof.conclusion is Conclusion.OK, result.proof


@pytest.mark.parametrize(
    ("body", "guarantee"),
    [
        # The missing-break mistake: every acceptable venue is booked.
        (
            "for v in search():\n    if v.deposit <= 50:\n"
            "        book(v.name, v.deposit)",
            "rules.at_most(1)",
        ),
        # Break before the effect: books every venue before the first match.
        (
            "for v in search():\n    if v.deposit <= 50:\n        break\n"
            "    book(v.name, v.deposit)",
            "rules.at_most(1)",
        ),
        # Break in the else arm: books every match until the first miss.
        (
            "for v in search():\n    if v.deposit <= 50:\n"
            "        book(v.name, v.deposit)\n    else:\n        break",
            "rules.at_most(1)",
        ),
        # The effect and the break are under different conditions.
        (
            "for v in search():\n    if v.deposit <= 50:\n"
            "        book(v.name, v.deposit)\n    if v.deposit <= 10:\n        break",
            "rules.at_most(1)",
        ),
        # A universal guarantee still checks every iteration up to the break.
        (
            "for v in search():\n    book(v.name, v.deposit)\n"
            "    if v.deposit <= 50:\n        break",
            "rules.each_deposit_at_most(50)",
        ),
        # The at-stop sum is exact: the one deposit can be 50.
        (FIRST_MATCH, "rules.deposits_at_most(49)"),
        # The at-stop count is exact: no venue may match, so nothing is booked.
        (FIRST_MATCH, "rules.at_least(1)"),
        # An effect after the loop is outside the loop's at-most-once rule.
        (FIRST_MATCH + '\nbook("late", 0)', "rules.at_most(1)"),
    ],
)
def test_break_refutes(layer: Path, body: str, guarantee: str) -> None:
    result = prove(layer, source(body, guarantee))
    assert result.proof.conclusion is Conclusion.FAIL, result.proof


@pytest.mark.parametrize(
    "guarantee", ["rules.at_least(1)", "rules.deposits_at_least(0)"]
)
def test_lower_bound_off_the_break_path_is_refused(layer: Path, guarantee: str) -> None:
    # The book happens on iterations before the break, so it is counted per
    # iteration: an over-approximation that is not admitted for lower bounds.
    body = (
        "for v in some():\n    book(v.name, v.deposit)\n"
        "    if v.deposit <= 50:\n        break"
    )
    result = prove(layer, source(body, guarantee))
    assert result.proof.conclusion is Conclusion.SKIP, result.proof
    assert isinstance(result.proof.error, UnsupportedError)
    assert "lower bound" in str(result.proof.error)


@pytest.mark.parametrize(
    ("body", "helpers", "message"),
    [
        (
            "for v in search():\n    for w in search():\n        book(w.name, 0)\n"
            "        break",
            "",
            "break inside a nested for-loop",
        ),
        (
            'for n in ["a", "b"]:\n    book(n, 0)\n    break',
            "",
            "not over a literal sequence or range(N)",
        ),
        (
            "for n in range(3):\n    break",
            "",
            "not over a literal sequence or range(N)",
        ),
        (
            "for v in search():\n    first(v.name)",
            "def first(name: str) -> None:\n"
            "    for w in search():\n        book(w.name, 0)\n        break\n",
            "nested in a loop over a trusted query",
        ),
        ("for v in search():\n    continue", "", "continue inside a for-loop"),
        ("for v in search():\n    return", "", "return inside a for-loop"),
    ],
)
def test_unsupported_breaks_are_refused(
    layer: Path, body: str, helpers: str, message: str
) -> None:
    result = prove(layer, source(body, helpers=helpers))
    assert result.proof.conclusion is Conclusion.SKIP, result.proof
    assert isinstance(result.proof.error, UnsupportedError)
    assert message in str(result.proof.error)


def test_break_executes_like_python(
    layer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    program = source(FIRST_MATCH + '\nnote("done")')
    assert prove(layer, program).ok
    execute(
        program,
        source_name="break.py",
        policy=build_policy(trusted_roots=[layer], import_roots=[layer.parent]),
        import_roots=[layer.parent],
    )
    assert capsys.readouterr().out.splitlines() == ["book b 40", "note done"]


@pytest.mark.parametrize(
    "body",
    [
        'for n in ["a", "b"]:\n    if n == "z":\n        break',
        "for v in search():\n    for w in search():\n        if False:\n"
        "            break",
    ],
)
def test_interpreter_refuses_the_same_breaks_statically(layer: Path, body: str) -> None:
    # The syntactic refusals, even of an unreached break, as the prover's.
    with pytest.raises(UnsupportedNode, match="break"):
        execute(
            source(body),
            source_name="break.py",
            policy=build_policy(trusted_roots=[layer], import_roots=[layer.parent]),
            import_roots=[layer.parent],
        )


STOP = "def stop() -> None:\n    break\n"

# A break with no for-loop around it in its own function. Python's parser
# accepts these (only compile() rejects them), and neither side compiles.
STRAY_BREAKS = [
    ("break\nbook('a', 0)", ""),
    ("for v in some():\n    stop()\n    book(v.name, v.deposit)", STOP),
    (
        "for v in some():\n    def inner() -> None:\n        break\n"
        "    inner()\n    book(v.name, v.deposit)",
        "",
    ),
]


@pytest.mark.parametrize(("body", "helpers"), STRAY_BREAKS)
def test_break_outside_its_own_loop_is_refused(
    layer: Path, body: str, helpers: str
) -> None:
    # Before the fix the helper's break was dropped by the prover, which then
    # proved at_least(1), while at run time it left main's loop: no booking.
    result = prove(layer, source(body, "rules.at_least(1)", helpers))
    assert result.proof.conclusion is Conclusion.SKIP, result.proof
    assert isinstance(result.proof.error, UnsupportedError)
    assert "break outside a for-loop" in str(result.proof.error)


@pytest.mark.parametrize(("body", "helpers"), STRAY_BREAKS)
def test_interpreter_refuses_a_break_outside_its_own_loop(
    layer: Path, body: str, helpers: str
) -> None:
    with pytest.raises(UnsupportedNode, match="break outside a for-loop"):
        execute(
            source(body, helpers=helpers),
            source_name="break.py",
            policy=build_policy(trusted_roots=[layer], import_roots=[layer.parent]),
            import_roots=[layer.parent],
        )


FIRST = (
    "def first() -> None:\n"
    "    for v in search():\n"
    "        if v.deposit <= 50:\n"
    "            book(v.name, v.deposit)\n"
    "            break\n"
)


@pytest.mark.parametrize(
    ("helpers", "guarantee", "conclusion"),
    [
        # The helper owns the breaking loop; at_stop survives the return.
        (FIRST, "rules.at_most(1)", Conclusion.OK),
        (FIRST, "rules.deposits_at_most(50)", Conclusion.OK),
        (FIRST.replace("            break\n", ""), "rules.at_most(1)", Conclusion.FAIL),
    ],
)
def test_helper_owned_breaking_loop_counts_once(
    layer: Path, helpers: str, guarantee: str, conclusion: Conclusion
) -> None:
    result = prove(layer, source("first()", guarantee, helpers))
    assert result.proof.conclusion is conclusion, result.proof


def test_interpreter_refuses_an_unreached_nested_break(layer: Path) -> None:
    body = (
        "for v in search():\n    if v.deposit < 0:\n"
        "        for w in search():\n            break"
    )
    with pytest.raises(UnsupportedNode, match="nested for-loop"):
        execute(
            source(body),
            source_name="break.py",
            policy=build_policy(trusted_roots=[layer], import_roots=[layer.parent]),
            import_roots=[layer.parent],
        )


def test_an_uncalled_nested_def_does_not_stop_a_proved_run(
    layer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The prover never reads the uncalled def, so the program proves; the
    # interpreter must not refuse it mid-run on the def's literal-loop break.
    body = (
        "for v in search():\n"
        "    def unused() -> None:\n"
        '        for n in ["a"]:\n'
        "            break\n"
        "    if v.deposit <= 50:\n"
        "        book(v.name, v.deposit)\n"
        "        break"
    )
    program = source(body)
    assert prove(layer, program).proof.conclusion is Conclusion.OK
    execute(
        program,
        source_name="break.py",
        policy=build_policy(trusted_roots=[layer], import_roots=[layer.parent]),
        import_roots=[layer.parent],
    )
    assert capsys.readouterr().out.splitlines() == ["book b 40"]


UNCONDITIONAL = "for v in some():\n    book(v.name, v.deposit)\n    break"
GUARDED_SOME = (
    "for v in some():\n"
    "    if v.deposit >= 0:\n"
    "        book(v.name, v.deposit)\n"
    "        break"
)
GUARDED_SEARCH = GUARDED_SOME.replace("some()", "search()")


@pytest.mark.parametrize(
    ("body", "guarantee", "conclusion"),
    [
        (FIRST_MATCH, "rules.none()", Conclusion.FAIL),
        (FIRST_MATCH, "rules.distinct_deposits()", Conclusion.OK),
        (FIRST_MATCH, "rules.pricey_at_most(1)", Conclusion.OK),
        (FIRST_MATCH, "rules.pricey_at_least(1)", Conclusion.FAIL),
        # The at-stop sum is exact and ``Venue.deposit`` is an unconstrained
        # int, so even "at least 0" fails: the counterexample is a negative
        # deposit on row 0, the only row booked.
        (UNCONDITIONAL, "rules.deposits_at_least(0)", Conclusion.FAIL),
        (UNCONDITIONAL, "rules.deposits_at_least(1)", Conclusion.FAIL),
        # Guarded, the one booking (if any) has a non-negative deposit, so a
        # lower bound proves. ``some()`` is never empty; ``search()`` can be,
        # and then nothing is booked and the sum is 0.
        (GUARDED_SOME, "rules.deposits_at_least(0)", Conclusion.OK),
        (GUARDED_SOME, "rules.deposits_at_least(1)", Conclusion.FAIL),
        (GUARDED_SEARCH, "rules.deposits_at_least(0)", Conclusion.OK),
        (GUARDED_SEARCH, "rules.deposits_at_least(1)", Conclusion.FAIL),
    ],
)
def test_other_contract_shapes_over_a_breaking_loop(
    layer: Path, body: str, guarantee: str, conclusion: Conclusion
) -> None:
    result = prove(layer, source(body, guarantee))
    assert result.proof.conclusion is conclusion, result.proof


# A trusted result read inside a breaking query loop must be a function of the
# iteration, not one value shared by every row. If it were shared, the break
# condition ``has_room(v)`` would be the same on every row, so the model's
# stop index could only be 0 (book row 0) or the length (book nothing). With
# the query's postcondition making row 0 cheap, the proof would then be OK,
# while a real run that finds no room on row 0 books row 1 at any price. This
# is the false OK the clauz3-lean scope notes (docs/SCOPE.md, item 7)
# describe; the prover returns FAIL because trusted returns inside a symbolic
# loop are Skolem functions of the loop index (``*_by_iteration`` in
# ``_materialize_trusted_return``).
CHEAP_FIRST_EFFECTS = """import clauz3


class Venue(clauz3.Row):
    name: str
    deposit: int


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) == 0 or result[0].deposit <= 50)
def cheap_first() -> list[Venue]:
    return [Venue(name="a", deposit=10), Venue(name="b", deposit=90)]


@clauz3.trusted
def has_room(venue: Venue) -> bool:
    return venue.name == "b"


@clauz3.trusted
def status(venue: Venue) -> str:
    return "open" if venue.name == "b" else "full"


@clauz3.trusted
def book(name: str, deposit: int) -> None:
    print("book", name, deposit)
"""

CHEAP_FIRST_CONTRACTS = """from clauz3.spec import contract, effect

Book = effect("book")


@contract
def each_deposit_at_most(n: int):
    return Book.all(lambda b: b.deposit <= n)
"""


@pytest.fixture
def cheap_first(tmp_path: Path) -> Path:
    root = tmp_path / "cheap"
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "effects.py").write_text(CHEAP_FIRST_EFFECTS)
    (root / "contracts.py").write_text(CHEAP_FIRST_CONTRACTS)
    return root


def cheap_first_source(body: str, helpers: str = "") -> str:
    return (
        "import clauz3\n"
        "from cheap.effects import cheap_first, has_room, status, book, Venue\n"
        "from cheap import contracts as rules\n"
        f"{helpers}"
        "@clauz3.guarantee(rules.each_deposit_at_most(50))\n"
        "def main() -> None:\n"
        + "\n".join("    " + line for line in body.splitlines())
        + "\n"
    )


ROOM = (
    "for v in cheap_first():\n    if has_room(v):\n"
    "        book(v.name, v.deposit)\n        break"
)


@pytest.mark.parametrize(
    ("body", "helpers"),
    [
        (ROOM, ""),
        (
            "for v in cheap_first():\n    room = has_room(v)\n    if room:\n"
            "        book(v.name, v.deposit)\n        break",
            "",
        ),
        (
            'for v in cheap_first():\n    if status(v) == "open":\n'
            "        book(v.name, v.deposit)\n        break",
            "",
        ),
        (
            "for v in cheap_first():\n    if free(v):\n"
            "        book(v.name, v.deposit)\n        break",
            "def free(v: Venue) -> bool:\n    return has_room(v)\n",
        ),
    ],
    ids=["direct", "assigned", "string", "helper"],
)
def test_per_iteration_trusted_result_breaks_on_a_later_row(
    cheap_first: Path, capsys: pytest.CaptureFixture[str], body: str, helpers: str
) -> None:
    program = cheap_first_source(body, helpers)
    (result,) = prove_text(
        program, trusted_roots=[cheap_first], import_paths=[cheap_first.parent]
    )
    assert result.proof.conclusion is Conclusion.FAIL, result.proof
    assert result.proof.description == "guarantee"

    # The FAIL is the right answer: a real run books row 1 at 90.
    execute(
        program,
        source_name="room.py",
        policy=build_policy(
            trusted_roots=[cheap_first], import_roots=[cheap_first.parent]
        ),
        import_roots=[cheap_first.parent],
    )
    assert capsys.readouterr().out.splitlines() == ["book b 90"]


def test_per_iteration_trusted_result_control_proves(cheap_first: Path) -> None:
    """Guarding on the row's own deposit proves, so the FAILs above are not vacuous."""

    body = ROOM.replace("if has_room(v):", "if has_room(v) and v.deposit <= 50:")
    (result,) = prove_text(
        cheap_first_source(body),
        trusted_roots=[cheap_first],
        import_paths=[cheap_first.parent],
    )
    assert result.proof.conclusion is Conclusion.OK, result.proof
