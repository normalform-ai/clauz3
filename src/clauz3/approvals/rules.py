"""A Datalog-style rule language for approval policies.

The JSON policy format (:mod:`clauz3.approvals.policy`) holds *ground* rules:
each clause is a contract expression with literal arguments. This module adds a
small text language whose rules may have variables bound by facts the user
supplies, such as a contacts table, and compiles it to that same ground form.
Evaluation is then the existing entailment check, unchanged, so a Permit is
sound for exactly the reason a JSON ``auto_approved`` rule is: the prover showed
that the program entails every instantiated clause.

A policy has five kinds of statement::

    use tennis = cz3tools.tennis.trusted.contracts.      % contract vocabulary
    contact("pat@example.com").                          % a user fact
    facts contact(str) from "contacts.csv" with header.  % user facts from a file
    reachable(A) :- contact(A).                          % a derived relation
    permit weekend_court "one cheap weekend court"       % a decision rule
        within [tennis.Slots, tennis.Book] :-
        proves(tennis.max_bookings(1),
               tennis.on_days({D | weekend(D)})).

A decision rule's body joins user relations (looked up in the facts, never in
the agent's program) with one kind of contract literal:

- ``permit`` needs ``proves(c1, ..., cn)``: it fires when the program entails
  the conjunction for *some* solution of the user atoms;
- ``deny`` needs exactly one ``not proves(c1, ..., cn)``: it fires when *some*
  solution's conjunction is not entailed, so it compiles to one
  ``unless_proven`` rule holding every solution's clauses.

A permit's optional ``within [k1, ..., km]`` makes it a standing *grant*: the
kinds ``ki`` (event classes or effect relations of a ``use`` module) are all a
program may do, and the ``proves`` conjunction constrains them. The compiled
rule carries them as ``within``, and the approval service then also proves the
program makes no call outside them.

A set term ``{X | body}`` becomes the finite list of the ``X`` that satisfy
``body``, so a contract over a list (``only_emails([...])``) reads it as a
membership predicate. The design note ``docs/design/rule-language.md`` gives
the grammar, semantics and soundness argument.

>>> policy = compile_rules('''
...     use pol = cz3tools.email.trusted.contracts.
...     blocked("ceo@example.com").
...     blocked("press@example.com").
...     deny avoid_blocked :- blocked(A), not proves(pol.recipient_at_most(A, 0)).
... ''')
>>> for clause in policy["rules"][0]["unless_proven"]:
...     print(clause)
pol.recipient_at_most('ceo@example.com', 0)
pol.recipient_at_most('press@example.com', 0)
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from clauz3.approvals.policy import (
    ApprovalPolicy,
    ApprovalPolicyError,
    approval_policy_from_dict,
)

#: The file suffix ``load_approval_policy`` reads as this language.
RULES_SUFFIX = ".rules"

Value = str | int | float


class RuleSyntaxError(ApprovalPolicyError):
    """A rule file does not parse, or breaks a static rule of the language."""


# --- abstract syntax ------------------------------------------------------


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class ListTerm:
    items: tuple[Term, ...]


@dataclass(frozen=True)
class SetOf:
    """``{var | body}``: the finite set of ``var`` values satisfying ``body``."""

    var: Var
    body: tuple[Atom, ...]


Term = Value | Var | ListTerm | SetOf


@dataclass(frozen=True)
class Atom:
    """A user relation applied to terms: ``contact(A)``."""

    relation: str
    args: tuple[Term, ...]


@dataclass(frozen=True)
class ContractCall:
    """A contract from a ``use`` module: ``tennis.max_price(40)``."""

    name: str  # dotted, starting with a declared alias
    args: tuple[Term, ...]


@dataclass(frozen=True)
class DecisionRule:
    decision: str  # "permit" or "deny"
    name: str
    reason: str | None
    atoms: tuple[Atom, ...]
    calls: tuple[ContractCall, ...]
    # A permit's grant kinds, ``alias.Name`` each, or ``None`` without ``within``.
    within: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Derivation:
    head: Atom
    body: tuple[Atom, ...]


#: Column types a ``facts`` directive may declare, with the pattern a cell must
#: match: the same number syntax an inline fact accepts, and for ``str`` no
#: leading or trailing whitespace (``" bob@x"`` is never silently a new value).
COLUMN_TYPES = {
    "str": r"(?s)(?:\S(?:.*\S)?)?",
    "int": r"-?\d+",
    "float": r"-?\d+(?:\.\d+)?",
}


@dataclass(frozen=True)
class FactFile:
    """``facts rel(str, int) from "file.csv" with header.``: a relation's rows.

    ``path`` is as written, relative to the rules file. ``header`` says whether
    the file's first row names the columns (and is not a fact).
    """

    relation: str
    types: tuple[str, ...]
    path: str
    header: bool
    line: int


@dataclass(frozen=True)
class RuleProgram:
    imports: tuple[tuple[str, str], ...]
    facts: tuple[Atom, ...]
    derivations: tuple[Derivation, ...]
    decisions: tuple[DecisionRule, ...]
    fact_files: tuple[FactFile, ...] = ()


# --- lexer ----------------------------------------------------------------

_TOKEN = re.compile(
    r"""
    (?P<space>\s+|%[^\n]*)
  | (?P<string>"(?:[^"\\\n]|\\.)*")
  | (?P<number>-?\d+(?:\.\d+)?)
  | (?P<name>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)
  | (?P<punct>:-|[(),.{}\[\]|=])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str
    line: int


def _tokens(text: str) -> list[_Token]:
    """Split rule text into tokens, dropping whitespace and ``%`` comments.

    A dotted name is one token, so ``a.b`` never reads as a statement end.

    >>> [t.text for t in _tokens('p("x", 1). % done')]
    ['p', '(', '"x"', ',', '1', ')', '.']
    """
    tokens: list[_Token] = []
    position = 0
    line = 1
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise RuleSyntaxError(f"line {line}: unexpected {text[position]!r}")
        kind = match.lastgroup
        assert kind is not None
        if kind != "space":
            tokens.append(_Token(kind, match.group(), line))
        line += match.group().count("\n")
        position = match.end()
    return tokens


# --- parser ---------------------------------------------------------------


class _Parser:
    def __init__(self, text: str) -> None:
        self._tokens = _tokens(text)
        self._index = 0
        self._anonymous = 0

    def _peek(self, offset: int = 0) -> _Token | None:
        index = self._index + offset
        return self._tokens[index] if index < len(self._tokens) else None

    def _next(self) -> _Token:
        token = self._peek()
        if token is None:
            raise RuleSyntaxError("unexpected end of rules")
        self._index += 1
        return token

    def _at(self, text: str) -> bool:
        token = self._peek()
        return token is not None and token.text == text and token.kind != "string"

    def _expect(self, text: str) -> _Token:
        token = self._next()
        if token.text != text or token.kind == "string":
            raise RuleSyntaxError(
                f"line {token.line}: expected {text!r}, found {token.text!r}"
            )
        return token

    def _name(self, *, dotted: bool = False) -> _Token:
        token = self._next()
        if token.kind != "name" or (not dotted and "." in token.text):
            raise RuleSyntaxError(
                f"line {token.line}: expected a name, found {token.text!r}"
            )
        return token

    def program(self) -> RuleProgram:
        imports: list[tuple[str, str]] = []
        facts: list[Atom] = []
        derivations: list[Derivation] = []
        decisions: list[DecisionRule] = []
        fact_files: list[FactFile] = []
        while self._peek() is not None:
            if self._at("use"):
                imports.append(self._use())
            elif self._at("facts"):
                fact_files.append(self._fact_file())
            elif self._at("permit") or self._at("deny"):
                decisions.append(self._decision())
            else:
                head = self._atom()
                if self._at(":-"):
                    self._next()
                    derivations.append(Derivation(head, self._atoms()))
                else:
                    facts.append(head)
                self._expect(".")
        return RuleProgram(
            tuple(imports),
            tuple(facts),
            tuple(derivations),
            tuple(decisions),
            tuple(fact_files),
        )

    def _fact_file(self) -> FactFile:
        line = self._expect("facts").line
        relation = self._name().text
        if relation in _KEYWORDS or _is_variable(relation):
            raise RuleSyntaxError(f"line {line}: unexpected {relation!r}")
        self._expect("(")
        types = [self._column_type()]
        while self._at(","):
            self._next()
            types.append(self._column_type())
        self._expect(")")
        self._expect("from")
        token = self._next()
        if token.kind != "string":
            raise RuleSyntaxError(
                f"line {token.line}: expected a quoted file name, found {token.text!r}"
            )
        path = _string(token)
        if Path(path).suffix.lower() not in _DELIMITERS:
            raise RuleSyntaxError(
                f"line {token.line}: fact file {path!r} must end in .csv or .tsv"
            )
        if Path(path).is_absolute() or ".." in Path(path).parts or "\\" in path:
            raise RuleSyntaxError(
                f"line {token.line}: fact file {path!r} must be a relative path "
                "inside the rules file's folder"
            )
        token = self._next()
        if token.text not in ("with", "without") or token.kind == "string":
            raise RuleSyntaxError(
                f"line {token.line}: expected 'with header' or 'without header', "
                f"found {token.text!r}"
            )
        self._expect("header")
        self._expect(".")
        return FactFile(relation, tuple(types), path, token.text == "with", line)

    def _column_type(self) -> str:
        token = self._name()
        if token.text not in COLUMN_TYPES:
            raise RuleSyntaxError(
                f"line {token.line}: column type must be one of "
                f"{', '.join(COLUMN_TYPES)}, found {token.text!r}"
            )
        return token.text

    def _use(self) -> tuple[str, str]:
        self._expect("use")
        alias = self._name().text
        self._expect("=")
        module = self._name(dotted=True).text
        self._expect(".")
        return alias, module

    def _decision(self) -> DecisionRule:
        decision = self._next().text
        name = self._name().text
        reason = None
        token = self._peek()
        if token is not None and token.kind == "string":
            reason = _string(self._next())
        within = None
        if self._at("within"):
            line = self._next().line
            if decision != "permit":
                raise RuleSyntaxError(f"line {line}: only a permit has 'within'")
            within = self._kinds()
        self._expect(":-")
        atoms: list[Atom] = []
        positive: list[ContractCall] = []
        negative: list[tuple[ContractCall, ...]] = []
        while True:
            if self._at("not"):
                self._next()
                negative.append(self._proves())
            elif self._at("proves"):
                positive.extend(self._proves())
            else:
                atoms.append(self._atom())
            if not self._at(","):
                break
            self._next()
        self._expect(".")
        if decision == "permit":
            if negative or not positive:
                raise RuleSyntaxError(f"permit {name}: needs proves(...) only")
            calls = tuple(positive)
        else:
            if positive or len(negative) != 1:
                raise RuleSyntaxError(
                    f"deny {name}: needs exactly one 'not proves(...)' only"
                )
            calls = negative[0]
        return DecisionRule(decision, name, reason, tuple(atoms), calls, within)

    def _kinds(self) -> tuple[str, ...]:
        """``[alias.Name, ...]``: a grant's kinds, possibly none."""
        self._expect("[")
        kinds: list[str] = []
        while not self._at("]"):
            if kinds:
                self._expect(",")
            token = self._name(dotted=True)
            if token.text.count(".") != 1:
                raise RuleSyntaxError(
                    f"line {token.line}: grant kind {token.text!r} must be "
                    "alias.Name, an event class or effect relation of a 'use' module"
                )
            kinds.append(token.text)
        self._expect("]")
        return tuple(kinds)

    def _proves(self) -> tuple[ContractCall, ...]:
        self._expect("proves")
        self._expect("(")
        calls = [self._call()]
        while self._at(","):
            self._next()
            calls.append(self._call())
        self._expect(")")
        return tuple(calls)

    def _call(self) -> ContractCall:
        token = self._name(dotted=True)
        if "." not in token.text:
            raise RuleSyntaxError(
                f"line {token.line}: contract {token.text!r} needs a 'use' alias"
            )
        return ContractCall(token.text, self._args())

    def _atom(self) -> Atom:
        token = self._name()
        if token.text in _KEYWORDS or _is_variable(token.text):
            raise RuleSyntaxError(f"line {token.line}: unexpected {token.text!r}")
        return Atom(token.text, self._args())

    def _atoms(self) -> tuple[Atom, ...]:
        atoms = [self._atom()]
        while self._at(","):
            self._next()
            atoms.append(self._atom())
        return tuple(atoms)

    def _args(self) -> tuple[Term, ...]:
        self._expect("(")
        args: list[Term] = []
        if not self._at(")"):
            args.append(self._term())
            while self._at(","):
                self._next()
                args.append(self._term())
        self._expect(")")
        return tuple(args)

    def _term(self) -> Term:
        token = self._next()
        if token.kind == "string":
            return _string(token)
        if token.kind == "number":
            return float(token.text) if "." in token.text else int(token.text)
        if token.text == "_":
            # Each anonymous variable is distinct, as in Prolog.
            # ``#`` cannot occur in a lexed name, so no user variable collides.
            self._anonymous += 1
            return Var(f"_#{self._anonymous}")
        if token.kind == "name" and _is_variable(token.text):
            return Var(token.text)
        if token.text == "[":
            items: list[Term] = []
            if not self._at("]"):
                items.append(self._term())
                while self._at(","):
                    self._next()
                    items.append(self._term())
            self._expect("]")
            return ListTerm(tuple(items))
        if token.text == "{":
            var = self._term()
            if not isinstance(var, Var):
                raise RuleSyntaxError(f"line {token.line}: '{{' must name a variable")
            self._expect("|")
            body = self._atoms()
            self._expect("}")
            return SetOf(var, body)
        raise RuleSyntaxError(f"line {token.line}: unexpected {token.text!r}")


_KEYWORDS = frozenset({"use", "facts", "permit", "deny", "not", "proves"})


def _is_variable(name: str) -> bool:
    """Prolog convention: a variable starts with an upper-case letter or ``_``.

    >>> _is_variable("Addr"), _is_variable("contact")
    (True, False)
    """
    return "." not in name and (name[0].isupper() or name[0] == "_")


def _string(token: _Token) -> str:
    r"""Decode a double-quoted string: a backslash takes the next character
    literally, so ``\"`` is a quote and ``\\`` a backslash (``\n`` is ``n``).

    >>> _string(_Token("string", '"a\\"b"', 1))
    'a"b'
    """
    return re.sub(r"\\(.)", r"\1", token.text[1:-1])


def parse_rules(text: str) -> RuleProgram:
    """Parse rule text and check the language's static rules.

    >>> program = parse_rules('use t = m. w("sat"). permit p :- proves(t.f(1)).')
    >>> program.facts
    (Atom(relation='w', args=('sat',)),)
    >>> parse_rules('permit p :- weekend(D).')
    Traceback (most recent call last):
    ...
    clauz3.approvals.rules.RuleSyntaxError: permit p: needs proves(...) only
    """
    program = _Parser(text).program()
    _check(program)
    return program


# --- static checks --------------------------------------------------------


def _variables(term: Term) -> set[str]:
    """Variables a term needs bound from outside (a set term binds its own)."""
    if isinstance(term, Var):
        return {term.name}
    if isinstance(term, ListTerm):
        return set().union(*(_variables(item) for item in term.items))
    return set()


def _shown(names: set[str]) -> list[str]:
    """Variable names for an error message, with anonymous ones shown as ``_``.

    >>> _shown({"Y", "_#2"})
    ['Y', '_']
    """
    return sorted("_" if name.startswith("_#") else name for name in names)


def _atom_variables(atoms: tuple[Atom, ...]) -> set[str]:
    return {name for atom in atoms for arg in atom.args for name in _variables(arg)}


def _set_terms(term: Term) -> Iterator[SetOf]:
    if isinstance(term, SetOf):
        yield term
    elif isinstance(term, ListTerm):
        for item in term.items:
            yield from _set_terms(item)


def _check(program: RuleProgram) -> None:
    aliases = [alias for alias, _ in program.imports]
    if len(set(aliases)) != len(aliases):
        raise RuleSyntaxError(f"duplicate 'use' alias in {aliases}")

    arity: dict[str, int] = {}

    def record(atom: Atom) -> None:
        if arity.setdefault(atom.relation, len(atom.args)) != len(atom.args):
            raise RuleSyntaxError(
                f"relation {atom.relation!r} used with {len(atom.args)} and "
                f"{arity[atom.relation]} arguments"
            )

    for fact in program.facts:
        record(fact)
        if not all(isinstance(arg, Value) for arg in fact.args):
            raise RuleSyntaxError(f"fact {fact.relation} must be ground constants")
    for fact_file in program.fact_files:
        record(Atom(fact_file.relation, tuple(Var(t) for t in fact_file.types)))
    for derivation in program.derivations:
        head = derivation.head
        record(head)
        if not all(isinstance(arg, Value | Var) for arg in head.args):
            raise RuleSyntaxError(f"rule head {head.relation} takes plain terms")
        unbound = _atom_variables((head,)) - _atom_variables(derivation.body)
        if unbound:
            raise RuleSyntaxError(
                f"rule for {head.relation}: {_shown(unbound)} not in its body"
            )
    defined = set(arity)

    def check_atoms(atoms: tuple[Atom, ...], where: str) -> None:
        for atom in atoms:
            if atom.relation not in defined:
                raise RuleSyntaxError(f"{where}: no facts or rules for {atom.relation}")
            if arity[atom.relation] != len(atom.args):
                raise RuleSyntaxError(
                    f"{where}: {atom.relation} takes {arity[atom.relation]} arguments"
                )
            if not all(isinstance(arg, Value | Var) for arg in atom.args):
                raise RuleSyntaxError(f"{where}: {atom.relation} takes plain terms")

    for derivation in program.derivations:
        check_atoms(derivation.body, f"rule for {derivation.head.relation}")
    names = [rule.name for rule in program.decisions]
    if len(set(names)) != len(names):
        raise RuleSyntaxError(f"duplicate decision rule name in {names}")
    for rule in program.decisions:
        where = f"{rule.decision} {rule.name}"
        check_atoms(rule.atoms, where)
        bound = _atom_variables(rule.atoms)
        for kind in rule.within or ():
            if kind.split(".")[0] not in aliases:
                raise RuleSyntaxError(f"{where}: no 'use' alias for {kind}")
        for call in rule.calls:
            if call.name.split(".")[0] not in aliases:
                raise RuleSyntaxError(f"{where}: no 'use' alias for {call.name}")
            for arg in call.args:
                unbound = _variables(arg) - bound
                if unbound:
                    raise RuleSyntaxError(
                        f"{where}: {_shown(unbound)} not bound by a user relation"
                    )
                for set_term in _set_terms(arg):
                    check_atoms(set_term.body, where)
                    if set_term.var.name in bound:
                        raise RuleSyntaxError(
                            f"{where}: {{{set_term.var.name} | ...}} reuses a "
                            "variable the rule body already binds"
                        )
                    if set_term.var.name not in _atom_variables(set_term.body):
                        raise RuleSyntaxError(
                            f"{where}: {{{set_term.var.name} | ...}} must use "
                            f"{set_term.var.name} in its body"
                        )


# --- fact files -----------------------------------------------------------

_DELIMITERS = {".csv": ",", ".tsv": "\t"}


@dataclass(frozen=True)
class LoadedFacts:
    """The rows one ``facts`` directive read, and the bytes they came from."""

    source: FactFile
    absolute: Path
    sha256: str
    rows: tuple[tuple[Value, ...], ...]

    def audit(self) -> dict[str, object]:
        """The compiled policy's record of this file: what was read, and its hash."""
        return {
            "relation": f"{self.source.relation}/{len(self.source.types)}",
            "path": self.source.path,
            "sha256": self.sha256,
            "rows": len(self.rows),
        }


def read_fact_file(fact_file: FactFile, base: Path) -> LoadedFacts:
    r"""Read a ``facts`` directive's file, relative to ``base`` (the rules' folder).

    Fail closed: a missing file, a file the csv module cannot parse, or a row
    whose column count or cell syntax does not match the declared columns is a
    load error. A blank line is a row with no columns, so it is an error too.

    >>> import tempfile
    >>> folder = Path(tempfile.mkdtemp())
    >>> _ = (folder / "a.tsv").write_text("who\tcap\npat\t3\n")
    >>> program = parse_rules('facts cap(str, int) from "a.tsv" with header.')
    >>> read_fact_file(program.fact_files[0], folder).rows
    (('pat', 3),)
    >>> _ = (folder / "a.tsv").write_text("who\tcap\npat\tx\n")
    >>> read_fact_file(program.fact_files[0], folder)
    Traceback (most recent call last):
    ...
    clauz3.approvals.rules.RuleSyntaxError: a.tsv line 2, column 2: 'x' is not int
    """
    path = base / fact_file.path
    where = f"facts {fact_file.relation} (line {fact_file.line})"
    if not path.is_file():
        raise RuleSyntaxError(f"{where}: fact file not found: {path}")
    data = path.read_bytes()
    try:
        # Translate the csv module's and the decoder's errors into a load
        # error that names the file; nothing is skipped.
        reader = csv.reader(
            # utf-8-sig drops the byte order mark spreadsheets write, which
            # would otherwise become part of the first cell.
            io.StringIO(data.decode("utf-8-sig"), newline=""),
            delimiter=_DELIMITERS[path.suffix.lower()],
            strict=True,
        )
        records = [(reader.line_num, cells) for cells in reader]
    except (csv.Error, UnicodeDecodeError) as exc:
        raise RuleSyntaxError(f"{fact_file.path}: {exc}") from exc
    if fact_file.header and not records:
        raise RuleSyntaxError(f"{fact_file.path}: declared 'with header' but empty")
    arity = len(fact_file.types)
    rows: list[tuple[Value, ...]] = []
    for index, (line, cells) in enumerate(records):
        if len(cells) != arity:
            raise RuleSyntaxError(
                f"{fact_file.path} line {line}: {len(cells)} columns, "
                f"but {fact_file.relation} takes {arity}"
            )
        if index > 0 or not fact_file.header:
            rows.append(_typed_row(fact_file, line, cells))
    return LoadedFacts(
        fact_file, path.absolute(), hashlib.sha256(data).hexdigest(), tuple(rows)
    )


def _typed_row(fact_file: FactFile, number: int, cells: list[str]) -> tuple[Value, ...]:
    row: list[Value] = []
    for column, (kind, cell) in enumerate(zip(fact_file.types, cells, strict=True)):
        if not re.fullmatch(COLUMN_TYPES[kind], cell):
            raise RuleSyntaxError(
                f"{fact_file.path} line {number}, column {column + 1}: "
                f"{cell!r} is not {kind}"
                + (" (leading or trailing whitespace)" if kind == "str" else "")
            )
        row.append(
            int(cell) if kind == "int" else float(cell) if kind == "float" else cell
        )
    return tuple(row)


def read_fact_files(program: RuleProgram, base: Path | None) -> tuple[LoadedFacts, ...]:
    """Read every ``facts`` directive of ``program``; ``base`` is the rules' folder."""
    if not program.fact_files:
        return ()
    if base is None:
        raise RuleSyntaxError(
            "'facts ... from' needs a rules file: paths are relative to it"
        )
    return tuple(read_fact_file(fact_file, base) for fact_file in program.fact_files)


# --- evaluation and compilation ------------------------------------------

Model = Mapping[str, frozenset[tuple[Value, ...]]]
Binding = Mapping[str, Value]


def _match(atom: Atom, row: tuple[Value, ...], binding: Binding) -> Binding | None:
    extended = dict(binding)
    for arg, value in zip(atom.args, row, strict=True):
        if isinstance(arg, Var):
            if extended.setdefault(arg.name, value) != value:
                return None
        elif arg != value:
            return None
    return extended


def _solutions(
    atoms: tuple[Atom, ...], model: Model, binding: Binding
) -> Iterator[Binding]:
    """Every extension of ``binding`` satisfying ``atoms`` in ``model`` (a join)."""
    if not atoms:
        yield binding
        return
    first, rest = atoms[0], atoms[1:]
    for row in sorted(model.get(first.relation, frozenset()), key=_order):
        extended = _match(first, row, binding)
        if extended is not None:
            yield from _solutions(rest, model, extended)


def _order(value: object) -> tuple[str, str]:
    return (type(value).__name__, repr(value))


def least_model(
    program: RuleProgram, loaded: Iterable[LoadedFacts] = ()
) -> dict[str, frozenset[tuple[Value, ...]]]:
    """The facts closed under the derivation rules (naive bottom-up Datalog).

    ``loaded`` holds rows read from fact files, merged with the inline facts.

    Positive Datalog over a finite set of constants has a unique least model,
    reached in finitely many rounds.

    >>> program = parse_rules('''
    ...     edge("a", "b"). edge("b", "c").
    ...     path(X, Y) :- edge(X, Y).
    ...     path(X, Z) :- edge(X, Y), path(Y, Z).
    ... ''')
    >>> sorted(least_model(program)["path"])
    [('a', 'b'), ('a', 'c'), ('b', 'c')]
    """
    model: dict[str, set[tuple[Value, ...]]] = {}
    for fact in program.facts:
        model.setdefault(fact.relation, set()).add(_ground_row(fact, {}))
    for facts in loaded:
        model.setdefault(facts.source.relation, set()).update(facts.rows)
    for rule in program.derivations:
        model.setdefault(rule.head.relation, set())
    changed = True
    while changed:
        changed = False
        frozen = {name: frozenset(rows) for name, rows in model.items()}
        for rule in program.derivations:
            for binding in _solutions(rule.body, frozen, {}):
                row = _ground_row(rule.head, binding)
                if row not in model[rule.head.relation]:
                    model[rule.head.relation].add(row)
                    changed = True
    return {name: frozenset(rows) for name, rows in model.items()}


def _ground_row(atom: Atom, binding: Binding) -> tuple[Value, ...]:
    return tuple(
        binding[arg.name] if isinstance(arg, Var) else arg  # type: ignore[misc]
        for arg in atom.args
    )


def _ground(term: Term, model: Model, binding: Binding) -> object:
    if isinstance(term, Var):
        return binding[term.name]
    if isinstance(term, ListTerm):
        return [_ground(item, model, binding) for item in term.items]
    if isinstance(term, SetOf):
        values = {
            solution[term.var.name]
            for solution in _solutions(term.body, model, binding)
        }
        return sorted(values, key=_order)
    return term


def _render(call: ContractCall, model: Model, binding: Binding) -> str:
    """The ground contract expression, as a JSON policy clause holds it."""
    args = ", ".join(repr(_ground(arg, model, binding)) for arg in call.args)
    return f"{call.name}({args})"


def compile_program(
    program: RuleProgram, loaded: tuple[LoadedFacts, ...] = ()
) -> dict[str, object]:
    """Ground every decision rule against the user's facts, as JSON policy data.

    ``loaded`` is what :func:`read_fact_files` read for the program's ``facts``
    directives. Each file is listed under ``fact_files`` with its content hash,
    so a decision can be traced to the data it was grounded against.

    A ``permit`` rule becomes one ``auto_approved`` rule per distinct solution,
    so it fires when any instance is entailed. A ``deny`` rule becomes a single
    ``auto_rejected`` rule whose ``unless_proven`` lists every solution's
    clauses: some instance fails to be entailed exactly when their conjunction
    does. A rule with no solutions compiles to nothing.
    """
    if len(loaded) != len(program.fact_files):
        raise RuleSyntaxError("read the program's fact files before compiling it")
    model = least_model(program, loaded)
    rules: list[dict[str, object]] = []
    for rule in program.decisions:
        instances: dict[tuple[str, ...], Binding] = {}
        for binding in _solutions(rule.atoms, model, {}):
            clauses = tuple(_render(call, model, binding) for call in rule.calls)
            instances.setdefault(clauses, binding)
        if not instances:
            continue
        reason = {"reason": rule.reason} if rule.reason is not None else {}
        within = {"within": list(rule.within)} if rule.within is not None else {}
        if rule.decision == "deny":
            conjunction = list(dict.fromkeys(c for key in instances for c in key))
            rules.append(
                {
                    "name": rule.name,
                    "decision": "auto_rejected",
                    **reason,
                    "unless_proven": conjunction,
                }
            )
            continue
        for clauses, binding in instances.items():
            rules.append(
                {
                    "name": _instance_name(rule.name, binding),
                    "decision": "auto_approved",
                    **reason,
                    **within,
                    "when_proven": list(clauses),
                }
            )
    audit = {"fact_files": [facts.audit() for facts in loaded]} if loaded else {}
    return {
        "version": 1,
        "imports": dict(program.imports),
        **audit,
        "rules": rules,
    }


def _instance_name(name: str, binding: Binding) -> str:
    """Name a permit instance by its binding: ``court[A='pat@example.com']``.

    >>> _instance_name("court", {"A": "pat@example.com", "N": 1})
    "court[A='pat@example.com', N=1]"
    >>> _instance_name("court", {})
    'court'
    """
    if not binding:
        return name
    pairs = ", ".join(f"{var}={value!r}" for var, value in sorted(binding.items()))
    return f"{name}[{pairs}]"


def compile_rules(text: str, base: Path | None = None) -> dict[str, object]:
    """Parse and compile rule text to JSON policy data.

    ``base`` is the folder ``facts ... from`` paths are relative to; rule text
    that loads no files needs none.
    """
    program = parse_rules(text)
    return compile_program(program, read_fact_files(program, base))


def load_rule_policy(path: Path) -> ApprovalPolicy:
    """Load a ``.rules`` file as an :class:`ApprovalPolicy`.

    The policy records the hash of the rules file and of every fact file it
    read, so :func:`clauz3.approvals.policy.check_policy_unchanged` can refuse
    it once any of them changes.
    """
    if not path.is_file():
        raise ApprovalPolicyError(f"approval policy not found: {path}")
    data = path.read_bytes()
    program = parse_rules(data.decode("utf-8"))
    loaded = read_fact_files(program, path.parent)
    policy = approval_policy_from_dict(compile_program(program, loaded))
    sources = ((path.absolute(), hashlib.sha256(data).hexdigest()),) + tuple(
        (facts.absolute, facts.sha256) for facts in loaded
    )
    return replace(policy, sources=sources)


__all__ = [
    "COLUMN_TYPES",
    "RULES_SUFFIX",
    "FactFile",
    "LoadedFacts",
    "RuleProgram",
    "RuleSyntaxError",
    "compile_program",
    "compile_rules",
    "least_model",
    "load_rule_policy",
    "parse_rules",
    "read_fact_file",
    "read_fact_files",
]
