from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.scope_only("read"))
def main() -> None:
    connect("notes", "read")
    connect("calendar", "read")
