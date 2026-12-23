from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    open_doc,
)

import clauz3


@clauz3.guarantee(docs.only_new_docs())
def main() -> None:
    doc = open_doc("1existingDocId")
    append_text(doc, "an edit to an existing document")
