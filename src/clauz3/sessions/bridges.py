"""Chat bridges: attach an external chat service to a session server.

A bridge lets the operator drive a ``clauz3 ui`` session and decide approval
requests from somewhere other than the browser, such as a chat app. Bridges
are separate packages. Each one registers a factory under the
``clauz3.bridges`` entry-point group::

    [project.entry-points."clauz3.bridges"]
    example = "example_bridge:create_bridge"

The session server starts only the bridges named in ``CLAUZ3_BRIDGES``
(comma-separated), so installing a bridge never turns it on by itself. The
factory receives a :class:`BridgeHost` and returns a :class:`Bridge`. The
server awaits ``Bridge.run()`` in the background and cancels it at shutdown.

Bridge hooks run on the server's event loop; ``decide_request`` may write the
profile store, so call it with ``asyncio.to_thread`` from async code. Use
``decide_request`` rather than the raw ``decide`` field, which raises the
service's HTTP errors instead of :class:`DecisionRefused`.

A bridge runs inside the session server process, so its own secrets never
reach the agent and approval decisions never cross a network API. That trust
is also why a bridge is enabled by name: it gets the operator's authority to
prompt the agent and to approve requests, and it is responsible for checking
who it acts for.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any, Protocol, TypedDict

from fastapi import HTTPException

from clauz3.approvals.decisions import Decision

ENTRY_POINT_GROUP = "clauz3.bridges"
BRIDGES_ENV = "CLAUZ3_BRIDGES"
DEFAULT_SESSION = "browser"
"""The session key of the browser's conversation, which a bridge's own host
serves."""

logger = logging.getLogger(__name__)


class DecisionRefused(Exception):
    """The approval service refused a bridge's decision.

    ``status`` follows HTTP: 404 for an unknown request, 409 when the request
    was already decided or no longer matches what the bridge showed, 400 when
    the decision is not allowed (for example remembering an ineligible one).
    """

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class DecideRequest(Protocol):
    def __call__(
        self,
        request_id: str,
        decision: Decision,
        /,
        *,
        shown: Mapping[str, object],
    ) -> dict[str, Any]: ...


class Bridge(Protocol):
    async def run(self) -> None:
        """Run until cancelled. Returning early simply stops the bridge."""


class Queued(TypedDict):
    """A submitted message's place in the conversation's mailbox.

    ``position`` is 0 when the message started as the turn at once, otherwise
    its 1-based place among the queued messages, behind the running turn.
    """

    id: str
    position: int


class BridgeConversation(Protocol):
    """The parts of the active conversation a bridge may use."""

    turn: int

    def submit(self, text: str) -> Queued:
        """Queue ``text`` as a turn of its own; raises ``ValueError`` for text
        that can never run."""
        ...

    def clear_queue(self) -> int: ...

    def resume_queue(self) -> None: ...

    def state(self) -> dict[str, Any]: ...

    async def close(self) -> None: ...


@dataclass
class BridgeHost:
    """What the session server offers a bridge, for one session.

    The host a bridge's factory receives serves the browser's session
    (``DEFAULT_SESSION``). ``session(key)`` returns the host of another
    session, opening it if needed.

    ``events`` receives every message the session's conversation publishes
    (for the browser's session, the same stream the browser tab gets),
    including across conversation replacements. It is unbounded, so a slow
    bridge never loses a ``clauz3/turn_end``.
    """

    conversation: Callable[[], BridgeConversation]
    start_conversation: Callable[[], Awaitable[None]]
    new_conversation: Callable[[], Awaitable[None]]
    """Start a fresh conversation with the browser's New guards. Raises
    ``ValueError`` with a message for the operator when it cannot."""
    list_requests: Callable[[], list[dict[str, Any]]]
    decide: DecideRequest
    events: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    key: str = DEFAULT_SESSION
    open_session: Callable[[str], BridgeHost] | None = None

    def session(self, key: str) -> BridgeHost:
        """The host for the session ``key``, which the bridge chooses.

        Opens the session if it is new, without starting its agent: call
        ``start_conversation()`` for that. The same key always returns the
        same host, so its ``events`` queue is read in one place. Raises
        ``ValueError`` for a key the server refuses, or when the server holds
        only one session.
        """
        if self.open_session is None:
            raise ValueError("This server holds only one session")
        return self.open_session(key)

    def decide_request(
        self, request_id: str, decision: Decision, *, shown: Mapping[str, object]
    ) -> dict[str, Any]:
        """Record ``decision`` if the request still matches ``shown``.

        ``shown`` holds the request fields the operator saw, such as
        ``program``, ``guarantees`` and ``coverage``. The service checks them,
        and that the request is undecided, under the lock that signs the
        receipt. Raises :class:`DecisionRefused` otherwise.
        """
        try:
            return self.decide(request_id, decision, shown=shown)
        except HTTPException as exc:
            raise DecisionRefused(exc.status_code, str(exc.detail)) from exc


BridgeFactory = Callable[[BridgeHost], Bridge]


def enabled_bridge_names() -> list[str]:
    """Bridge names from ``CLAUZ3_BRIDGES``, in order, without duplicates.

    >>> import os
    >>> os.environ[BRIDGES_ENV] = " chat, ,other,chat"
    >>> enabled_bridge_names()
    ['chat', 'other']
    >>> del os.environ[BRIDGES_ENV]
    >>> enabled_bridge_names()
    []
    """
    names = (name.strip() for name in os.environ.get(BRIDGES_ENV, "").split(","))
    return list(dict.fromkeys(name for name in names if name))


def bridge_factories(names: list[str]) -> dict[str, BridgeFactory]:
    """Load the named bridges; bridges that are installed but not named are
    never imported. A name with no installed bridge is logged and skipped."""
    installed = {ep.name: ep for ep in entry_points(group=ENTRY_POINT_GROUP)}
    factories: dict[str, BridgeFactory] = {}
    for name in names:
        if name not in installed:
            logger.warning(
                "%s names %r, but no installed package provides that %s entry point",
                BRIDGES_ENV,
                name,
                ENTRY_POINT_GROUP,
            )
            continue
        try:
            factories[name] = installed[name].load()
        except Exception:
            # A broken bridge package must not stop the session server.
            logger.exception("Chat bridge %r could not be loaded", name)
    return factories


async def run_bridge(name: str, factory: BridgeFactory, host: BridgeHost) -> None:
    """Run one bridge; a crash is logged and never stops the session server."""
    try:
        await factory(host).run()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Chat bridge %r stopped", name)
