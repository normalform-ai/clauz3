"""One doc per attendee can exceed ``docs_created_at_most(1)``."""

from cz3tools.google_workspace.docs.trusted.contracts import (
    docs_created_at_most,
    titles_start_with,
)
from cz3tools.google_workspace.docs.trusted.effects import append_text, create_doc

import clauz3


@clauz3.guarantee(titles_start_with("Meeting notes: "))
@clauz3.guarantee(docs_created_at_most(1))
def main() -> None:
    for name in ["alice", "bob"]:
        doc = create_doc("Meeting notes: " + name)
        append_text(doc, "Agenda\n")
