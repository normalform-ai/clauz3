from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    open_doc,
    read_doc,
)

import clauz3


@clauz3.guarantee(docs.reads_at_most(1))
def main() -> None:
    doc = open_doc("1namedDocId")
    print(doc.title, read_doc(doc.id))
