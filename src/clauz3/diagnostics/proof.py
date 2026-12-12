"""Optional proof monitoring; never supplies assumptions or changes obligations."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, TypeAlias


class ProofDeadlineExceeded(TimeoutError):
    """The operator's proof deadline expired; no approval may be requested.

    A deadline is never a disproof: nothing was shown false, the proof simply
    did not finish in the time the operator allows.
    """


@dataclass
class Monitor:
    #: The :func:`time.process_time` value at which the proof's CPU budget is
    #: spent. CPU time, not wall time, so a loaded machine slows a proof down
    #: without turning it into a refusal; the supervisor keeps a separate,
    #: larger wall-clock backstop.
    cpu_deadline: float
    emit: Callable[[dict[str, object]], None]
    expected: dict[tuple[Any, int], tuple[Any, dict[str, object]]] = field(
        default_factory=dict
    )
    obligation: int = 0
    #: When monitoring began, on both clocks, to measure the proof's CPU share.
    cpu_started: float = field(default_factory=time.process_time)
    wall_started: float = field(default_factory=time.monotonic)

    def cpu_share(self) -> float:
        """The fraction of one core this proof has had since monitoring began.

        Below :data:`SHARE_WINDOW` seconds there is too little to measure and
        the share counts as a whole core. It is clamped to
        :data:`MIN_CPU_SHARE`, so a stalled proof cannot stretch a solver
        timeout without bound (the supervisor's wall-clock backstop still
        bounds the whole proof).

        >>> monitor = Monitor(cpu_deadline=30.0, emit=print)
        >>> monitor.wall_started = time.monotonic() - 1000
        >>> monitor.cpu_started = time.process_time() - 100  # a tenth of a core
        >>> round(monitor.cpu_share(), 1)
        0.1
        >>> monitor.cpu_started = time.process_time()  # starved: the floor
        >>> monitor.cpu_share() == MIN_CPU_SHARE
        True
        >>> monitor.wall_started = time.monotonic() + 1000  # nothing to measure
        >>> monitor.cpu_share()
        1.0
        """
        wall = time.monotonic() - self.wall_started
        if wall < SHARE_WINDOW:
            return 1.0
        share = (time.process_time() - self.cpu_started) / wall
        return min(1.0, max(MIN_CPU_SHARE, share))


#: Seconds of monitoring before the proof's CPU share is measured.
SHARE_WINDOW = 0.25
#: The smallest CPU share a solver timeout is stretched for (50x).
MIN_CPU_SHARE = 0.02

#: Progress phase a worker reports when its proof's CPU budget runs out.
DEADLINE_EXCEEDED = "deadline_exceeded"
#: Progress-only worker event carrying the CPU time used so far.
HEARTBEAT = "heartbeat"
#: Progress-only worker event: an effect needed a service scope the user has
#: not granted. Sent on the private progress channel, never program output,
#: so a program cannot forge the Connect card it drives.
NOT_CONNECTED = "not_connected"
#: Progress-only worker event: a consent flow the program stopped waiting
#: for, handed to the session bridge to finish after the worker exits.
#: Carries the PKCE verifier, so the bridge never copies it into the record.
CONSENT_PENDING = "consent_pending"

_CURRENT: ContextVar[Monitor | None] = ContextVar("proof_monitor", default=None)
_CALL: ContextVar[dict[str, object] | None] = ContextVar("proof_call", default=None)
SourceLocations: TypeAlias = dict[tuple[int, int], dict[str, object]]
_SOURCE: ContextVar[tuple[Any, SourceLocations | None] | None] = ContextVar(
    "proof_source", default=None
)


@contextmanager
def monitoring(monitor: Monitor) -> Iterator[None]:
    token = _CURRENT.set(monitor)
    try:
        yield
    finally:
        _CURRENT.reset(token)


@contextmanager
def source_scope(module: Any, locations: SourceLocations | None) -> Iterator[None]:
    """Scope diagnostic positions to one proved module; never mutate solver ASTs."""
    token = _SOURCE.set((module, locations))
    try:
        yield
    finally:
        _SOURCE.reset(token)


def location(node: Any) -> dict[str, object]:
    position: dict[str, object] = {"line": node.lineno, "column": node.col_offset + 1}
    if scope := _SOURCE.get():
        module, locations = scope
        if node.root() is not module:
            # A trusted module may itself have been rewritten by the loader;
            # its AST coordinates are not certified original-file positions.
            return {"source_kind": "library", "module": node.root().name}
        if locations is not None:
            return locations.get(
                (node.lineno, node.col_offset), {"source_kind": "generated_proof"}
            )
    return {"source_kind": "submitted", **position}


@contextmanager
def call_site(node: Any) -> Iterator[None]:
    token = _CALL.set({**location(node), "call": node.as_string()[:300]})
    try:
        yield
    finally:
        _CALL.reset(token)


def remember(expr: Any, **details: object) -> None:
    if monitor := _CURRENT.get():
        # Retain the expression as well as its ID, preventing ID reuse while
        # constructing the remaining obligations. IDs are local to a Z3 context;
        # identical expressions keep their first location. Metadata is never solved.
        monitor.expected.setdefault(
            (expr.ctx, expr.get_id()), (expr, {**(_CALL.get() or {}), **details})
        )


def details(expr: Any) -> dict[str, object]:
    if monitor := _CURRENT.get():
        item = monitor.expected.get((expr.ctx, expr.get_id()))
        if item is not None:
            return item[1]
    return {}


def inherit(previous: Any, current: Any) -> None:
    if metadata := details(previous):
        remember(current, **metadata)


def active() -> bool:
    return _CURRENT.get() is not None


def phase(name: str, **fields: object) -> None:
    if monitor := _CURRENT.get():
        monitor.emit({"phase": name, **fields})


def remaining_cpu_ms() -> int | None:
    """The CPU budget left, in milliseconds; ``None`` when no proof is monitored.

    Unlike :func:`solver_timeout_ms` this never raises, for optional work that
    should be skipped rather than turn a finished verdict into a deadline.
    """
    monitor = _CURRENT.get()
    if monitor is None:
        return None
    return int((monitor.cpu_deadline - time.process_time()) * 1000)


def solver_timeout_ms(default_ms: int) -> int:
    """One solver check's wall-clock timeout; refuse once the budget is spent.

    ``default_ms`` is how long the check may run on an idle core, and it is
    clamped to the CPU budget left. Z3 measures its timeout in wall time, so
    on a loaded host, where the proof gets only part of a core, the timeout is
    stretched by that share: the check gets about the same CPU time it would
    get on an idle machine, and no more than the budget left while the share
    holds. If the host frees up mid-check, the worker's CPU watchdog is the
    hard cap. A check that still times out reports ``unknown``, which never
    counts as proved.
    """
    monitor = _CURRENT.get()
    if monitor is None:
        return default_ms
    remaining = monitor.cpu_deadline - time.process_time()
    if remaining <= 0:
        phase(DEADLINE_EXCEEDED)
        raise ProofDeadlineExceeded("the proof used its whole CPU budget")
    cpu_ms = min(default_ms, remaining * 1000)
    return max(1, int(cpu_ms / monitor.cpu_share()))


def checking(description: str, metadata: dict[str, object] | None) -> None:
    if monitor := _CURRENT.get():
        monitor.obligation += 1
        phase(
            "proving",
            obligation=monitor.obligation,
            description=description,
            **(metadata or {}),
        )


def result(conclusion: str, message: str) -> None:
    if monitor := _CURRENT.get():
        phase(
            "proving",
            obligation=monitor.obligation,
            conclusion=conclusion,
            result=message[:1000],
        )
