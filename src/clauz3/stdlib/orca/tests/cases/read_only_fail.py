from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import deny_prompt, status

import clauz3


@clauz3.guarantee(orca.read_only())
def main() -> None:
    print(status("ctx_123"))
    print(deny_prompt("ctx_123", "apr_1", "use clauz3 run"))
