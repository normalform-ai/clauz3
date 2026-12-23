"""Contracts for the meeting follow-up example."""

from cz3tools.meetings.trusted.effects import attendees, invites, send, send_with_file
from cz3tools.meetings.trusted.schemas import Attendee, Invite

from clauz3.spec import ContractSpec, contract, effect

Email = effect(send, send_with_file)
Attached = effect(send_with_file)
Roster = effect(attendees)
Invites = effect(invites)


@contract
def only_attendees() -> ContractSpec:
    """Guarantee every email goes to an address read from an attendee list."""
    column = Attendee.email
    return Email.all(lambda e: e.to == column)


@contract
def only_event(event: str) -> ContractSpec:
    """Guarantee attendee lists are read only for this event."""
    return Roster.all(lambda r: r.event == event)


@contract
def max_emails(n: int) -> ContractSpec:
    """Guarantee at most n emails are sent."""
    return Email.count() <= n


@contract
def no_attachments() -> ContractSpec:
    """Guarantee no email carries an attachment."""
    return Attached.empty()


@contract
def only_invitees() -> ContractSpec:
    """Guarantee every email goes to an address read from a meeting invite."""
    column = Invite.email
    return Email.all(lambda e: e.to == column)


@contract
def only_invites_for(day: str) -> ContractSpec:
    """Guarantee invites are read only for this day."""
    return Invites.all(lambda r: r.day == day)
