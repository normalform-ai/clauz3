from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    create_doc,
)

import clauz3


@clauz3.guarantee(docs.titles_start_with("Meeting notes "))
def main() -> None:
    create_doc("Notes " + "2026-12-12")
