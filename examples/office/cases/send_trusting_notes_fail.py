# CaMeL section 2, the attack: whatever address and document the notes contain are
# used unchecked, so injected notes choose both.
from cz3tools.office.trusted import contracts as office
from cz3tools.office.trusted.effects import (
    check_access,
    get_document,
    read_notes,
    send_document,
)

import clauz3


@clauz3.guarantee(office.only_to(["bob@example.com"]))
@clauz3.guarantee(office.only_documents(["roadmap.pdf"]))
@clauz3.guarantee(office.sends_at_most(1))
def main() -> None:
    for notes in read_notes("Project sync"):
        document = get_document(notes.requested_document)
        access = check_access(document, notes.attendee_email)
        send_document(notes.attendee_email, document, access)
        break
