from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.connections_at_most(1))
def main() -> None:
    connect("notes", "read")
    connect("notes", "write")
