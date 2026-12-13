from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    replace_text,
)

import clauz3


@clauz3.guarantee(docs.no_text_contains("CONFIDENTIAL"))
@clauz3.guarantee(docs.only_edit_docs([]))
def main() -> None:
    doc = create_doc("Notes")
    append_text(doc, "Agenda: TBD\n")
    replace_text(doc, "TBD", "status, risks")
