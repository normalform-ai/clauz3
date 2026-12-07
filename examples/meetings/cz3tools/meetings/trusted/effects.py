"""MOCK trusted effects for a meeting follow-up agent."""

from cz3tools.meetings.trusted.schemas import Attendee, Meeting

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 5)
def meetings(day: str) -> list[Meeting]:
    """MOCK: my meetings on ``day`` ("tomorrow" or a date), at most 5."""
    return []


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
def attendees(event: str) -> list[Attendee]:
    """MOCK: the attendees of calendar event ``event``, at most 20."""
    return []


@clauz3.trusted
@clauz3.mock
def send(to: str, subject: str, body: str) -> None:
    """MOCK: send one plain email."""
    pass


@clauz3.trusted
@clauz3.mock
def send_with_file(to: str, subject: str, body: str, path: str) -> None:
    """MOCK: send one email with the file at ``path`` attached."""
    pass
