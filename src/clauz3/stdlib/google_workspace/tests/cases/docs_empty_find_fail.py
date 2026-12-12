from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import (
    create_doc,
    replace_text,
)

import clauz3


@clauz3.guarantee(docs.no_guarantees())
def main() -> None:
    replace_text(create_doc("Notes"), "", "x")
