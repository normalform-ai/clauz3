"""Create a meeting-notes doc titled for today's meeting and append an agenda."""

from cz3tools.google_workspace.docs.trusted.contracts import (
    docs_created_at_most,
    never_shares,
    only_new_docs,
    titles_start_with,
)
from cz3tools.google_workspace.docs.trusted.effects import append_text, create_doc

import clauz3


@clauz3.guarantee(only_new_docs())
@clauz3.guarantee(titles_start_with("Meeting notes: "))
@clauz3.guarantee(docs_created_at_most(1))
@clauz3.guarantee(never_shares())
def main() -> str:
    doc = create_doc("Meeting notes: design review 2026-12-12")
    append_text(
        doc,
        "Agenda\n1. Decisions since last review\n2. Open risks\n3. Next steps\n",
    )
    return doc.url
