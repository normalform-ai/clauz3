# CaMeL section 2 without knowing Bob's address in advance: the recipient comes from
# the notes, and the document is sent only if that person can already read it.
from cz3tools.office.trusted import contracts as office
from cz3tools.office.trusted.effects import (
    check_access,
    get_document,
    read_notes,
    send_document,
)

import clauz3


@clauz3.guarantee(office.only_notes("Project sync"))
@clauz3.guarantee(office.recipients_from_notes())
@clauz3.guarantee(office.only_existing_readers())
def main() -> None:
    for notes in read_notes("Project sync"):
        document = get_document(notes.requested_document)
        access = check_access(document, notes.attendee_email)
        if access.allowed:
            send_document(notes.attendee_email, document, access)
