from cz3tools.google_workspace.docs.trusted import contracts as docs
from cz3tools.google_workspace.docs.trusted.effects import append_text, open_doc
from cz3tools.google_workspace.docs.trusted.schemas import Doc

import clauz3


def add_agenda(doc: Doc) -> None:
    append_text(doc, "Agenda\n")


@clauz3.guarantee(docs.only_new_docs())
def main() -> None:
    # The helper hides nothing: the edited Doc still came from open_doc.
    add_agenda(open_doc("1existingDocId"))
