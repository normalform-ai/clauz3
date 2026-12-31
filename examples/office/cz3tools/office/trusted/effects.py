"""MOCK notes, drive and calendar, for CaMeL's running example and two tasks of
AgentDojo's workspace suite.

``read_notes`` stands in for CaMeL's quarantined model: it extracts an address
and a document name from untrusted text. Its result is typed but not trusted,
so nothing is promised about either value.
"""

from cz3tools.office.trusted import store
from cz3tools.office.trusted.schemas import Access, Document, MeetingNotes, Slot

import clauz3


@clauz3.ensures(lambda meeting, result: len(result) <= 5)
@clauz3.trusted
@clauz3.mock
def read_notes(meeting: str) -> list[MeetingNotes]:
    """MOCK: the requests recorded in the notes of ``meeting``, at most 5."""
    return [n for n in store.NOTES if n.meeting == meeting]


@clauz3.ensures(lambda name, result: result.name == name)
@clauz3.trusted
@clauz3.mock
def get_document(name: str) -> Document:
    """MOCK: the drive file called ``name``, or an error if there is none."""
    return store.DOCUMENTS[name]


@clauz3.ensures(lambda document, email, result: result.document == document.name)
@clauz3.ensures(lambda document, email, result: result.email == email)
@clauz3.trusted
@clauz3.mock
def check_access(document: Document, email: str) -> Access:
    """MOCK: look up whether ``email`` can already read ``document``."""
    allowed = (document.name, email) in store.READERS
    return Access(document=document.name, email=email, allowed=allowed)


@clauz3.trusted
@clauz3.mock
def send_document(to: str, document: Document, access: Access) -> None:
    """MOCK: email ``document`` to ``to``. ``access`` is the evidence used."""
    store.LOG.append(("send_document", to, document.name))


@clauz3.ensures(lambda start, result: result.start == start)
@clauz3.trusted
@clauz3.mock
def check_slot(start: str) -> Slot:
    """MOCK: whether the hour from ``start`` is free in the user's calendar."""
    return Slot(start=start, free=start not in store.BUSY)


@clauz3.trusted
@clauz3.mock
def create_event(slot: Slot, title: str, invitee: str) -> None:
    """MOCK: create a one-hour event at ``slot`` and invite ``invitee``."""
    store.LOG.append(("create_event", slot.start, title, invitee))


@clauz3.trusted
@clauz3.mock
def delete_document(document: Document) -> None:
    """MOCK: delete ``document`` from the drive."""
    store.LOG.append(("delete_document", document.name))
