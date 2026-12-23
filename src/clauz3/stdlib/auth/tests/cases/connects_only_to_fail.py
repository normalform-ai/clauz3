from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.connects_only_to("notes"))
def main() -> None:
    connect("notes", "read")
    connect("calendar", "read")
