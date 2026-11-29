from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import status

import clauz3


@clauz3.guarantee(orca.no_dispatch())
def main() -> None:
    print(status("ctx_123"))
