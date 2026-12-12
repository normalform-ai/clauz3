from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    replace_text,
)

import clauz3


@clauz3.guarantee(docs.only_new_docs())
@clauz3.guarantee(docs.only_titles(["Meeting notes 2026-12-12"]))
@clauz3.guarantee(docs.docs_created_at_most(1))
@clauz3.guarantee(docs.never_shares())
def main() -> None:
    doc = create_doc("Meeting notes 2026-12-12")
    append_text(doc, "Agenda\n1. Status\n2. Risks\n")
    replace_text(doc, "Risks", "Risks and blockers")
    print(doc.url)
