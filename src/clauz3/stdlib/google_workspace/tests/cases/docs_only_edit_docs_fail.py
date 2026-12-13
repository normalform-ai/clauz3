from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    open_doc,
)

import clauz3


@clauz3.guarantee(docs.only_edit_docs(["1namedDocId"]))
def main() -> None:
    other = open_doc("1otherDocId")
    append_text(other, "\nAction items: none")
