from cz3tools.auth.trusted import contracts as auth

import clauz3


@clauz3.guarantee(auth.no_connections())
def main() -> int:
    return 1
