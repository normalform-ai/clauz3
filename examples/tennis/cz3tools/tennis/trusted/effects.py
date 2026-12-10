"""MOCK trusted effects for a weekly tennis-booking agent run from cron.

None of these restrict the agent: it may list any day's free slots, book any
slot on any day, and email anyone. The contracts decide which runs are
acceptable, so the user approves the program once and cron reruns it.

``free_slots`` is one query that returns rows, so a program iterates over its
result. Each iteration reads its own row; no trusted call inside the loop
decides whether the program books.
"""

from cz3tools.tennis.trusted.schemas import Slot

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 10)
@clauz3.mock
def free_slots(day: str, start: str, end: str) -> list[Slot]:
    """MOCK: free hours on the coming ``day`` from ``start`` to ``end``, at most 10."""
    return []


@clauz3.trusted
@clauz3.mock
def book(slot: Slot, day: str) -> None:
    """MOCK: book ``slot`` on the coming ``day``, paying ``slot.price``."""
    pass


@clauz3.trusted
@clauz3.mock
def email(to: str, text: str) -> None:
    """MOCK: send a short email."""
    pass
