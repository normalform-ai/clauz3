from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
)

import clauz3


@clauz3.guarantee(docs.no_edits())
def main() -> None:
    doc = create_doc("Empty for now")
    append_text(doc, "not allowed")
