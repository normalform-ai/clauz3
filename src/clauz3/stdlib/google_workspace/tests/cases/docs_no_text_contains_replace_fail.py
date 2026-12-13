from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    append_text,
    create_doc,
    replace_text,
)

import clauz3


@clauz3.guarantee(docs.no_text_contains("CONFIDENTIAL"))
def main() -> None:
    # A replacement cannot introduce what an append may not.
    doc = create_doc("Notes")
    append_text(doc, "marker")
    replace_text(doc, "marker", "CONFIDENTIAL: salaries")
