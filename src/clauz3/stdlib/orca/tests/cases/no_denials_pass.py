from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import read_result

import clauz3


@clauz3.guarantee(orca.no_denials())
@clauz3.guarantee(orca.read_only())
def main() -> None:
    print(read_result("ctx_123"))
