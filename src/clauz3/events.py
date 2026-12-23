"""Events: what a trusted call does to the world, declared next to the call.

A trusted function is a *tool*; an event is something the tool does to a
resource. Several tools can perform the same event --- ``read_file``, ``grep``
and ``copy`` all read a file --- so a contract stated over the event covers
every tool that performs it, including tools added later::

    class FsEvent(Event):
        path: str

    class Read(FsEvent): ...
    class Write(FsEvent): ...

    @clauz3.trusted
    @performs(lambda src, dest: [Read(src), Write(dest)])
    def copy(src: str, dest: str) -> None: ...

    @contract
    def never_read_under(prefix: str) -> ContractSpec:
        return Read.all(lambda e: not e.path.startswith(prefix))

An event class is a frozen dataclass and also a relation: ``Read.all(...)``,
``Read.empty()``, ``Read.count()`` and the rest query every event of that class
*or a subclass* that a reachable trusted call performed. Subclassing is how a
layer arranges its events: if ``Delete`` subclasses ``Write``, a read-only
contract over ``Write`` also forbids deletion.

The ``@performs`` builder mirrors the tool's parameters by name, like the
fluent :func:`clauz3.fluent.effect`, and may name any subset of them. Each
event field must be one of those parameters. The declaration is trusted: a
tool that performs an event it does not declare is invisible to contracts over
that event, exactly as an undeclared effect would be.
"""

from __future__ import annotations

import dataclasses
import inspect
import sys
from collections.abc import Callable, Container, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import GenericAlias
from typing import Any, ClassVar, TypeVar, cast, dataclass_transform

from clauz3 import spec
from clauz3.libraries.layout import alternate_tools_module
from clauz3.spec import (
    ContractSpec,
    FilteredRelation,
    Relation,
    RelationError,
    SumSpec,
)

F = TypeVar("F", bound=Callable[..., object])

#: The attribute ``@performs`` sets on a trusted function. The declaration
#: lives on the function, not in a registry, so it is whatever the selected
#: trusted layer's module holds: switching layers swaps the modules in
#: ``sys.modules`` without re-running decorators, and a global registry would
#: keep the last-imported layer's declarations.
PERFORMS_ATTRIBUTE = "__clauz3_performs__"

#: Names an event field may not take, because the class uses them as a relation.
_RESERVED = frozenset({"all", "where", "empty", "count", "sum", "distinct"})


@dataclass(frozen=True)
class _ParamRef:
    """A trusted-function parameter, standing in for an event field's value."""

    name: str


@dataclass_transform(frozen_default=True)
class Event:
    """Base class for events. Subclasses become frozen dataclasses."""

    _relation: ClassVar[EventRelation]
    # Set by the dataclass transform; declared so mypy sees a dataclass.
    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[Any]]]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        dataclass(frozen=True)(cls)
        clashes = sorted(
            field.name for field in dataclasses.fields(cls) if field.name in _RESERVED
        )
        if clashes:
            raise RelationError(
                f"event {cls.__name__} has fields {clashes!r}, which are reserved "
                "for querying it as a relation"
            )
        cls._relation = EventRelation(cls)

    @classmethod
    def all(cls, predicate: Callable[[Any], Any]) -> ContractSpec:
        return cls._relation.all(predicate)

    @classmethod
    def where(cls, predicate: Callable[[Any], Any]) -> FilteredRelation:
        return cls._relation.where(predicate)

    @classmethod
    def empty(cls) -> ContractSpec:
        return cls._relation.empty()

    @classmethod
    def count(cls) -> SumSpec:
        return cls._relation.count()

    @classmethod
    def sum(cls, selector: Callable[[Any], Any]) -> SumSpec:
        return cls._relation.sum(selector)

    @classmethod
    def distinct(cls, key: Callable[[Any], Any]) -> ContractSpec:
        return cls._relation.distinct(key)


class EventRelation(Relation):
    """The events of one class and its subclasses, derived from trusted calls."""

    fields: frozenset[str]

    def __init__(self, event: type[Event]) -> None:
        self.event = event
        self.key = _qualified(event)
        self.fields = frozenset(field.name for field in dataclasses.fields(event))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, EventRelation) and other.key == self.key

    def __hash__(self) -> int:
        return hash(self.key)

    def describe(self) -> str:
        return f"event {self.event.__name__}"

    def tools_read(self) -> Mapping[str, str]:
        return {}  # by event class, whichever tool performs it

    def derive(
        self, qualified_name: str, args: Mapping[str, Any]
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """The ``(event name, fields)`` of each matching event one call performs.

        >>> class Ping(Event):
        ...     host: str
        >>> import types
        >>> net = sys.modules["net"] = types.ModuleType("net")
        >>> @performs(lambda target: Ping(target))
        ... def ping(target: str, n: int) -> None: ...
        >>> net.ping = ping
        >>> list(EventRelation(Ping).derive("net.ping", {"target": "h", "n": 3}))
        [('Ping', {'host': 'h'})]
        >>> del sys.modules["net"]
        """

        for event in performed(qualified_name):
            # By name, not ``isinstance``: switching trusted layers can import
            # an events module twice, and a contract holding one copy's class
            # must still see events built from the other. Matching nothing
            # would make the contract hold vacuously. Two layers sharing a
            # dotted module name are refused by the prover (#111).
            if self.key not in map(_qualified, type(event).__mro__):
                continue
            values: dict[str, Any] = {}
            for field in dataclasses.fields(event):
                ref = getattr(event, field.name)
                if ref.name not in args:
                    raise RelationError(
                        f"{qualified_name} performs {type(event).__name__} from "
                        f"parameter {ref.name!r}, which the recorded call lacks"
                    )
                values[field.name] = args[ref.name]
            yield type(event).__name__, values

    def facts(self, ctx: Any) -> list[Any]:
        self.check_performed()
        derived = []
        for fact in ctx.facts:
            # A call whose function cannot be found would perform nothing,
            # and contracts over its events would hold vacuously.
            if spec._EFFECT_SIGNATURES is not None and (
                _resolve(fact.qualified_name) is None
            ):
                raise RelationError(
                    f"cannot find the trusted function {fact.qualified_name!r} "
                    "to read the events it performs"
                )
            for name, values in self.derive(fact.qualified_name, fact.args):
                # Same reachability, loop quantifiers and call as the tool.
                derived.append(fact._replace(name=name, args=values))
        return derived

    def check_performed(self) -> None:
        """Refuse an event that no trusted effect of the proof's layer performs.

        As with an unknown effect name, matching nothing is not a safe answer:
        every contract over the event would hold vacuously, whether because a
        tool lost its ``@performs`` or because names drifted. Checked only
        inside a proof, where the layer's files and effects are known.
        """

        if spec._EFFECT_SIGNATURES is None:
            return
        if self.key in _performed_in_layer(
            spec._EFFECT_SIGNATURES, spec._CHECKED_FILES
        ):
            return
        raise RelationError(
            f"no trusted effect in this proof's layer performs {self.describe()} "
            "or a subclass of it, so every contract over it would hold vacuously. "
            "Declare it with @performs on the effects that perform it."
        )


#: The event classes the current proof's layer performs, with the signatures
#: and files objects they were computed from. Both are fixed for a proof and
#: replaced by the next one, and holding them keeps a stale entry from matching
#: a later proof by a reused ``id``.
_PERFORMED_IN_LAYER: tuple[object, object, frozenset[str]] | None = None


def _performed_in_layer(
    effects: Container[str], files: Container[str]
) -> frozenset[str]:
    """Qualified names of every event class, with bases, the layer performs."""

    global _PERFORMED_IN_LAYER
    cached = _PERFORMED_IN_LAYER
    if cached is not None and cached[0] is effects and cached[1] is files:
        return cached[2]
    keys = frozenset(
        _qualified(cls)
        for _, events in _layer_declarations(effects, files)
        for event in events
        for cls in type(event).__mro__
    )
    _PERFORMED_IN_LAYER = (effects, files, keys)
    return keys


def _qualified(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _declared(func: object) -> tuple[Event, ...]:
    """The events ``func`` declares, looking past decorators above ``@performs``."""

    while func is not None:
        events = getattr(func, PERFORMS_ATTRIBUTE, None)
        if events is not None:
            return cast(tuple[Event, ...], events)
        func = getattr(func, "__wrapped__", None)
    return ()


def _layer_declarations(
    effects: Container[str], files: Container[str]
) -> Iterator[tuple[str, tuple[Event, ...]]]:
    """Each trusted effect in the selected layer's modules, with its events."""

    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        if not isinstance(source, str) or str(Path(source).resolve()) not in files:
            continue
        for name, value in list(vars(module).items()):
            if name in effects and callable(value):
                yield name, _declared(value)


def performed(qualified_name: str) -> tuple[Event, ...]:
    """The events the function named ``module.function`` performs.

    Resolved through ``sys.modules``, which holds the selected trusted layer's
    modules, and through ``__wrapped__`` past the decorators above
    ``@performs``. A function that declares nothing performs no events.

    >>> performed("os.path.join"), performed("no.such.module.f")
    ((), ())
    """

    return _declared(_resolve(qualified_name))


def _type_name(annotation: object) -> str:
    """An annotation's name, whether postponed (a string) or evaluated.

    >>> _type_name(int), _type_name("int"), _type_name(list[str])
    ('int', 'int', 'list[str]')
    """
    if isinstance(annotation, str):
        return annotation
    if isinstance(annotation, type) and not isinstance(annotation, GenericAlias):
        return annotation.__name__
    return str(annotation)


def _resolve(qualified_name: str) -> object:
    """The function named ``module.function`` in the installed modules, or None."""

    module_name, _, name = qualified_name.rpartition(".")
    module = sys.modules.get(module_name)
    alt = alternate_tools_module(module_name)
    if alt is not None and alt in sys.modules:
        alt_module = sys.modules[alt]
        if module is not None and module is not alt_module:
            return None
        if module is None:
            module = alt_module
            if spec._EFFECT_SIGNATURES is not None:
                source = getattr(module, "__file__", None)
                if (
                    not isinstance(source, str)
                    or str(Path(source).resolve()) not in spec._CHECKED_FILES
                ):
                    return None
    return getattr(module, name, None)


def performs(builder: Callable[..., Event | list[Event]]) -> Callable[[F], F]:
    """Declare the events a trusted function performs.

    ``builder`` takes (a subset of) the function's parameters by name and
    returns one event or a list of them. It is called once, at import, with a
    placeholder per parameter; at prove time each recorded call to the function
    is read as these events, with the call's arguments in place.

    Place it directly above the ``def``, below ``@clauz3.trusted``.
    """

    names = list(inspect.signature(builder).parameters)
    result = builder(**{name: _ParamRef(name) for name in names})
    events = tuple(result) if isinstance(result, list) else (result,)
    if not events:
        raise RelationError("@performs must declare at least one event")
    for event in events:
        if not isinstance(event, Event):
            raise RelationError(
                f"@performs must return Event instances, not {type(event).__name__}"
            )
        for field in dataclasses.fields(event):
            if not isinstance(getattr(event, field.name), _ParamRef):
                raise RelationError(
                    f"@performs: {type(event).__name__}.{field.name} must be a "
                    "parameter of the trusted function, not a computed value"
                )

    def decorate(func: F) -> F:
        parameters = inspect.signature(func).parameters
        unknown = sorted(set(names) - set(parameters))
        if unknown:
            raise RelationError(
                f"@performs on {func.__name__} names {unknown!r}, which are not "
                "its parameters"
            )
        # A prove-time fact omits defaults the call left out, while a concrete
        # trace binds them, so an event over one would differ between the two.
        unbound = sorted(
            name
            for name in names
            if parameters[name].default is not parameters[name].empty
            or parameters[name].kind
            in {parameters[name].VAR_POSITIONAL, parameters[name].VAR_KEYWORD}
        )
        if unbound:
            raise RelationError(
                f"@performs on {func.__name__} names {unbound!r}, which have "
                "defaults or are variadic; events need parameters every call binds"
            )
        # An event field takes the parameter's value, so their declared types
        # must agree; otherwise the mismatch surfaces only when a proof runs.
        for event in events:
            for field in dataclasses.fields(event):
                ref = getattr(event, field.name)
                declared = parameters[ref.name].annotation
                if declared is not parameters[ref.name].empty and _type_name(
                    declared
                ) != _type_name(field.type):
                    raise RelationError(
                        f"@performs on {func.__name__} maps {ref.name!r} "
                        f"({declared}) to {type(event).__name__}.{field.name} "
                        f"({field.type})"
                    )
        # A second @performs would replace the first; list every event in one.
        if _declared(func):
            raise RelationError(
                f"@performs on {func.__name__} is stacked; declare all of its "
                "events in one @performs"
            )
        setattr(func, PERFORMS_ATTRIBUTE, events)
        return func

    return decorate


#: What a grant may authorize: an event class (with its subclasses) or an
#: effect relation (the calls of the functions it names).
Kind = type[Event] | spec.EffectRelation


class Complement(Relation):
    """The trusted calls that fall outside a set of authorized kinds.

    A call is *inside* the kinds when an effect relation among them names its
    function, or when it declares at least one event and every event it
    declares is of a kind's class or a subclass of one. Every other call is
    outside, including a call that declares no events and is not named: the
    trace is closed-world, so an action no kind covers is not silently
    allowed. Whether a call is inside depends only on its function's
    declarations, never on its arguments, so the complement is itself a set
    of functions, and ``outside(...).empty()`` is an ordinary ``empty``
    contract over it.

    ``outside(Email).empty()`` holds for a program whose every trusted call
    sends email, by any tool that performs ``Email`` or a subclass of it. A
    tool installed later is covered exactly when its events are.

    >>> class Mail(Event):
    ...     to: str
    >>> class Newsletter(Mail): ...
    >>> class Booking(Event):
    ...     day: str
    >>> import types
    >>> errands = sys.modules["errands"] = types.ModuleType("errands")
    >>> @performs(lambda to: Mail(to))
    ... def send(to: str) -> None: ...
    >>> @performs(lambda to: Newsletter(to))
    ... def blast(to: str) -> None: ...
    >>> @performs(lambda to, day: [Mail(to), Booking(day)])
    ... def book_and_tell(to: str, day: str) -> None: ...
    >>> def lookup(name: str) -> str: ...
    >>> errands.send, errands.blast = send, blast
    >>> errands.book_and_tell, errands.lookup = book_and_tell, lookup
    >>> calls = ["errands.send", "errands.blast", "errands.book_and_tell",
    ...          "errands.lookup"]
    >>> [name for name in calls if outside(Mail).excludes(name)]
    ['errands.book_and_tell', 'errands.lookup']
    >>> [name for name in calls if outside(Mail, Booking).excludes(name)]
    ['errands.lookup']
    >>> del sys.modules["errands"]
    """

    #: A predicate over the complement may read no field: its calls share none.
    fields: frozenset[str] = frozenset()

    def __init__(self, kinds: tuple[Kind, ...]) -> None:
        for kind in kinds:
            if not (
                isinstance(kind, spec.EffectRelation)
                or (isinstance(kind, type) and issubclass(kind, Event))
            ):
                raise RelationError(
                    f"a grant authorizes event classes and effect relations, "
                    f"not {kind!r}"
                )
        if any(
            (isinstance(kind, spec.EffectRelation) and not kind.names) or kind is Event
            for kind in kinds
        ):
            # ``effect()`` covers every trusted call and ``Event`` every tool
            # that declares events, now and later, so the grant would be
            # (nearly) unbounded; a permit without ``within`` says so, and warns.
            raise RelationError(
                "effect() and Event cover every tool and cannot be grant kinds; "
                "name the effects or event classes the grant authorizes"
            )
        self.kinds = kinds
        self._effects = [
            kind for kind in kinds if isinstance(kind, spec.EffectRelation)
        ]
        self._event_keys = frozenset(
            _qualified(kind) for kind in kinds if isinstance(kind, type)
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Complement) and other.kinds == self.kinds

    def __hash__(self) -> int:
        return hash(self.kinds)

    def describe(self) -> str:
        names = [
            kind.__name__ if isinstance(kind, type) else kind.describe()
            for kind in self.kinds
        ]
        return f"calls outside {{{', '.join(names)}}}"

    def tools_read(self) -> Mapping[str, str]:
        return {}  # every tool but those named, so later ones too

    def excludes(self, qualified_name: str) -> bool:
        """Whether a call of the function ``module.function`` is outside."""

        name = qualified_name.rpartition(".")[2]
        if any(not effect.names or name in effect.names for effect in self._effects):
            return False
        events = performed(qualified_name)
        return not events or any(
            self._event_keys.isdisjoint(map(_qualified, type(event).__mro__))
            for event in events
        )

    def check_names(self, signatures: Mapping[str, tuple[str, ...]]) -> None:
        """Refuse an effect kind that names no trusted effect of the layer.

        A misspelt effect would authorize nothing; say so rather than send
        every request to a person without a reason.
        """
        for effect in self._effects:
            effect.check_names(signatures)

    def check_constraint(self, clause: str, contract: ContractSpec) -> None:
        """Refuse a grant clause that reads the calls of a tool, not its events.

        An authorized event class also authorizes tools installed later that
        perform it. A clause over ``effect(f)`` selects calls by function, so
        it would say nothing about those tools and the grant would approve
        their calls whatever the arguments. A clause over ``effect()`` reads
        every call, and one over the event class every tool that performs it,
        so both still constrain a later tool. A clause over a fluent reads the
        tools that update it, and a later tool need not. ``clause`` is the contract's
        source text, for the message.

        Checked only inside a proof, where the layer's effects are known.
        """

        if spec._EFFECT_SIGNATURES is None or not self._event_keys:
            return
        tools = spec.tools_read(contract)
        performers = {
            (name, kind.__name__)
            for name, events in _layer_declarations(
                spec._EFFECT_SIGNATURES, spec._CHECKED_FILES
            )
            if name in tools
            for event in events
            for kind in self.kinds
            if isinstance(kind, type)
            and _qualified(kind) in map(_qualified, type(event).__mro__)
        }
        if not performers:
            return
        name, kind_name = min(performers)
        raise RelationError(
            f"grant clause {clause} reads {tools[name]}, but 'within' "
            f"authorizes the event class {kind_name}, which {name} performs. "
            f"Another tool that performs {kind_name} would be authorized and "
            f"not constrained by this clause. Write the contract over "
            f"{kind_name} (such as {kind_name}.all(...)), or authorize "
            f"effect({name}) in 'within' instead of {kind_name}."
        )

    def facts(self, ctx: Any) -> list[Any]:
        if spec._EFFECT_SIGNATURES is not None:
            self.check_names(spec._EFFECT_SIGNATURES)
        return [fact for fact in ctx.facts if self.excludes(fact.qualified_name)]


def outside(*kinds: Kind) -> Complement:
    """The calls outside ``kinds``; ``outside(*kinds).empty()`` says there are none."""

    return Complement(tuple(kinds))
