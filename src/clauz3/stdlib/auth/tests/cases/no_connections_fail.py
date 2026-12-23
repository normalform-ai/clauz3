from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.no_connections())
def main() -> str:
    return connect("notes", "read")
