from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    read_doc,
)

import clauz3


@clauz3.guarantee(docs.read_only())
@clauz3.guarantee(docs.only_read_docs(["1namedDocId"]))
@clauz3.guarantee(docs.reads_at_most(1))
def main() -> None:
    print(read_doc("1namedDocId"))
