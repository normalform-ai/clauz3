from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import deny_prompt

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
def main() -> None:
    print(deny_prompt("ctx_999", "apr_1", "no"))
