"""MOCK trusted effects for an out-of-office responder."""

from cz3tools.inbox.trusted.schemas import Message

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
@clauz3.mock
def unread() -> list[Message]:
    """MOCK: up to 20 unread messages. Senders are whoever wrote in."""
    return []


@clauz3.trusted
@clauz3.mock
def reply(to: str, subject: str, body: str) -> None:
    """MOCK: send a plain reply."""
    pass


@clauz3.trusted
@clauz3.mock
def reply_with_file(to: str, subject: str, body: str, path: str) -> None:
    """MOCK: send a reply with the file at ``path`` attached."""
    pass
