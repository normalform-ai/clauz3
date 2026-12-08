"""MOCK trusted effects for a meeting follow-up agent."""

from cz3tools.meetings.trusted.schemas import Attendee, Invite

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 100)
@clauz3.mock
def invites(day: str) -> list[Invite]:
    """MOCK: one row per attendee of each of my meetings on ``day``, at most 100."""
    return []


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
@clauz3.mock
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
