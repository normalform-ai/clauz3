from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    open_doc,
    read_doc,
)

import clauz3


@clauz3.guarantee(docs.only_edit_docs(["1existingDocId"]))
def main() -> None:
    # Either branch edits a new document or the named one.
    if len(read_doc("1indexDocId")) > 0:
        append_text(open_doc("1existingDocId"), "Agenda\n")
    else:
        append_text(create_doc("Fresh notes"), "Agenda\n")
