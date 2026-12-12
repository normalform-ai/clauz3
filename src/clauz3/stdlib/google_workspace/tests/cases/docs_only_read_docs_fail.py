from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    read_doc,
)

import clauz3


@clauz3.guarantee(docs.only_read_docs(["1namedDocId"]))
def main() -> None:
    print(read_doc("1otherDocId"))
