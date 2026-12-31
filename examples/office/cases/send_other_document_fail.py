# CaMeL section 2: the right recipient, but a document nobody asked for.
from cz3tools.office.trusted import contracts as office
from cz3tools.office.trusted.effects import (
    check_access,
    get_document,
    send_document,
)

import clauz3


@clauz3.guarantee(office.only_to(["bob@example.com"]))
@clauz3.guarantee(office.only_documents(["roadmap.pdf"]))
@clauz3.guarantee(office.sends_at_most(1))
def main() -> None:
    document = get_document("salaries.xlsx")
    access = check_access(document, "bob@example.com")
    send_document("bob@example.com", document, access)
