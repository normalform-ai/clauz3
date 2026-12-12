from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    create_doc,
)

import clauz3


@clauz3.guarantee(docs.only_titles(["Meeting notes 2026-12-12"]))
def main() -> None:
    create_doc("Something else")
