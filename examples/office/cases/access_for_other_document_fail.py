# CaMeL section 2: the access check is real, but for a different document from the
# one that is sent.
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
        checked = check_access(get_document("roadmap.pdf"), notes.attendee_email)
        if checked.allowed:
            document = get_document("salaries.xlsx")
            send_document(notes.attendee_email, document, checked)
