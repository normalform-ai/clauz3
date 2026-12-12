from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
)

import clauz3


@clauz3.guarantee(docs.no_appended_text_contains("CONFIDENTIAL"))
def main() -> None:
    doc = create_doc("Notes")
    append_text(doc, "CONFIDENTIAL: salaries")
