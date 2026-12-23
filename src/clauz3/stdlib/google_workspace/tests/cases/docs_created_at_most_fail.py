from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    create_doc,
)

import clauz3


@clauz3.guarantee(docs.docs_created_at_most(1))
def main() -> None:
    create_doc("First")
    create_doc("Second")
