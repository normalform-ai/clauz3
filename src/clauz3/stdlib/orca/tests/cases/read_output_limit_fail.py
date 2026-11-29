from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import read_output

import clauz3


@clauz3.guarantee(orca.read_only())
def main() -> None:
    print(read_output("ctx_123", 5000))
