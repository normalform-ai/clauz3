from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import create_doc

import clauz3


@clauz3.guarantee(docs.no_guarantees())
def main() -> None:
    # gog would trim the title, so the created title would differ.
    create_doc("Notes ")
