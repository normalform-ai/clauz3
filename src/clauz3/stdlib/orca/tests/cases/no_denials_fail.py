from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import deny_prompt

import clauz3


@clauz3.guarantee(orca.no_denials())
def main() -> None:
    print(deny_prompt("ctx_123", "apr_1", "use clauz3 run"))
