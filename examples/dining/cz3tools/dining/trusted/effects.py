"""MOCK trusted effects for a restaurant-booking agent.

None of these restrict what the agent may do: ``search`` returns any
restaurants, ``first_slot`` any time, and ``book`` books any table on any
date. Which bookings are acceptable is a contract question.
"""

from cz3tools.dining.trusted.schemas import Restaurant

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
@clauz3.mock
def search(cuisine: str, party: int) -> list[Restaurant]:
    """MOCK: up to 20 restaurants serving ``cuisine`` that seat ``party``."""
    return []


@clauz3.trusted
@clauz3.mock
def first_slot(r: Restaurant, date: str, after: str) -> str:
    """MOCK: the first free time at ``r`` on ``date`` after ``after``, or ""."""
    return ""


@clauz3.trusted
@clauz3.mock
def book(r: Restaurant, date: str, time: str, deposit: int) -> None:
    """MOCK: book a table at ``r``, authorising a deposit of ``deposit``.

    The real effect refuses the booking when the restaurant asks for more
    than ``deposit``, so the authorised amount bounds what is charged.
    """
    pass
