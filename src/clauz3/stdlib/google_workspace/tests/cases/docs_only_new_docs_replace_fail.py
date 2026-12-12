from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    open_doc,
    replace_text,
)

import clauz3


@clauz3.guarantee(docs.only_new_docs())
def main() -> None:
    doc = open_doc("1existingDocId")
    replace_text(doc, "draft", "final")
