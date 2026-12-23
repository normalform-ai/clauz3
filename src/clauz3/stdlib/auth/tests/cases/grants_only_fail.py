from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.grants_only("notes", "read"))
def main() -> str:
    return connect("notes", "write")
