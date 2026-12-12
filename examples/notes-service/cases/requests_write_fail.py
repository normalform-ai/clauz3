from cz3tools.auth.trusted.contracts import grants_only
from cz3tools.auth.trusted.effects import connect
from cz3tools.notes.trusted import contracts as notes
from cz3tools.notes.trusted.effects import list_notes

import clauz3


# The guarantee says read only, but the program asks for write access.
@clauz3.guarantee(grants_only("notes", "read"))
@clauz3.guarantee(notes.no_writes())
def main() -> list[str]:
    if connect("notes", "write") == "connected":
        return list_notes()
    return []
