"""A title outside the agreed pattern breaks ``titles_start_with``."""

from cz3tools.google_workspace.docs.trusted.contracts import (
    only_new_docs,
    titles_start_with,
)
from cz3tools.google_workspace.docs.trusted.effects import append_text, create_doc

import clauz3


@clauz3.guarantee(only_new_docs())
@clauz3.guarantee(titles_start_with("Meeting notes: "))
def main() -> str:
    doc = create_doc("Design review 2026-12-12")
    append_text(doc, "Agenda\n")
    return doc.url
