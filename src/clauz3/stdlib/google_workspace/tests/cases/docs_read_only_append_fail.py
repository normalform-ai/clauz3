from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    open_doc,
)

import clauz3


@clauz3.guarantee(docs.read_only())
def main() -> None:
    doc = open_doc("1namedDocId")
    append_text(doc, "not allowed")
