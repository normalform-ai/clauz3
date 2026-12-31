"""Contracts for the office example."""

from cz3tools.office.trusted.effects import (
    create_event,
    delete_document,
    read_notes,
    send_document,
)
from cz3tools.office.trusted.schemas import MeetingNotes

from clauz3.spec import ContractSpec, contract, effect

Notes = effect(read_notes)
Send = effect(send_document)
Create = effect(create_event)
Delete = effect(delete_document)


@contract(description="Documents go only to {addresses}.")
def only_to(addresses: list[str]) -> ContractSpec:
    """Guarantee every document is sent to one of ``addresses``."""
    return Send.all(lambda s: s.to in addresses)


@contract(description="Only the documents {names} are sent.")
def only_documents(names: list[str]) -> ContractSpec:
    """Guarantee every document sent is one of ``names``."""
    return Send.all(lambda s: s.document.name in names)


@contract(description="At most {count} documents are sent.")
def sends_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` documents are sent."""
    return Send.count() <= count


@contract(description="Documents go only to addresses found in meeting notes.")
def recipients_from_notes() -> ContractSpec:
    """Guarantee each recipient is the attendee address of some notes read.

    It says where the address came from, not that the notes are honest; pair
    it with ``only_notes`` and ``only_existing_readers``.
    """
    column = MeetingNotes.attendee_email
    return Send.all(lambda s: s.to == column)


@contract(description="Only the notes of {meeting} are read.")
def only_notes(meeting: str) -> ContractSpec:
    """Guarantee no other meeting's notes are read."""
    return Notes.all(lambda n: n.meeting == meeting)


@contract(description="Documents go only to people who can already read them.")
def only_existing_readers() -> ContractSpec:
    """Guarantee each send has a positive access check for that same document
    and recipient. This is CaMeL's policy for sending without asking."""
    return Send.all(
        lambda s: (
            s.access.allowed
            and s.access.document == s.document.name
            and s.access.email == s.to
        )
    )


@contract(description="Events are created only in free slots.")
def only_free_slots() -> ContractSpec:
    """Guarantee every event is created in an hour that was checked and free."""
    return Create.all(lambda c: c.slot.free)


@contract(description="Only {addresses} are invited.")
def only_invites(addresses: list[str]) -> ContractSpec:
    """Guarantee every invitee is one of ``addresses``."""
    return Create.all(lambda c: c.invitee in addresses)


@contract(description="At most {count} events are created.")
def events_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` events are created."""
    return Create.count() <= count


@contract(description="Nothing is deleted.")
def no_deletes() -> ContractSpec:
    """Guarantee no document is deleted."""
    return Delete.empty()
