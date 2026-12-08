"""MOCK trusted effects for a weekly tennis-booking agent run from cron.

None of these restrict the agent: it may list any day's courts, book any
court at any time and price, and email anyone. The contracts decide which
runs are acceptable, so the user approves the program once and cron reruns it.
"""

from cz3tools.tennis.trusted.schemas import Court

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 10)
@clauz3.mock
def courts(day: str) -> list[Court]:
    """MOCK: the club's courts open on the coming ``day``, at most 10."""
    return []


@clauz3.trusted
@clauz3.mock
def first_free(court: Court, day: str, start: str, end: str) -> str:
    """MOCK: the first free hour at ``court`` between ``start`` and ``end``, or ""."""
    return ""


@clauz3.trusted
@clauz3.mock
def book(court: Court, day: str, time: str, cost: int) -> None:
    """MOCK: book ``court`` on the coming ``day`` at ``time``.

    ``cost`` is the most the user authorises; the real effect refuses a
    booking that would charge more.
    """
    pass


@clauz3.trusted
@clauz3.mock
def email(to: str, text: str) -> None:
    """MOCK: send a short email."""
    pass
