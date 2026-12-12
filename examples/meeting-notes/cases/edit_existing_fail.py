"""Appending the agenda to an existing doc breaks ``only_new_docs()``."""

from cz3tools.google_workspace.docs.trusted.contracts import (
    never_shares,
    only_new_docs,
)
from cz3tools.google_workspace.docs.trusted.effects import append_text, open_doc

import clauz3


@clauz3.guarantee(only_new_docs())
@clauz3.guarantee(never_shares())
def main() -> str:
    doc = open_doc("1teamNotesDocId")
    append_text(
        doc,
        "Agenda\n1. Decisions since last review\n2. Open risks\n3. Next steps\n",
    )
    return doc.url
