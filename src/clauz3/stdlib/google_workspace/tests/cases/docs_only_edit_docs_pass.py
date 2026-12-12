from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    open_doc,
)

import clauz3


@clauz3.guarantee(docs.only_edit_docs(["1namedDocId"]))
def main() -> None:
    named = open_doc("1namedDocId")
    append_text(named, "\nAction items: none")
    new = create_doc("Scratch")
    append_text(new, "fresh content")
