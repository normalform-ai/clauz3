from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.only_hosts(["local"]))
def main() -> None:
    print(
        dispatch("lab-box", "name:clauz3", "claude", "new-child", "Fix the flaky test.")
    )
