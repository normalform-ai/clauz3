from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    open_doc,
    read_doc,
)

import clauz3


@clauz3.guarantee(docs.only_new_docs())
def main() -> None:
    # On one branch the edited document is an existing one.
    if len(read_doc("1indexDocId")) > 0:
        append_text(open_doc("1existingDocId"), "Agenda\n")
    else:
        append_text(create_doc("Fresh notes"), "Agenda\n")
