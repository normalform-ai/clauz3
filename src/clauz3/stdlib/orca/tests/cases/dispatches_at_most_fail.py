from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.dispatches_at_most(1))
def main() -> None:
    print(
        dispatch("local", "name:clauz3", "claude", "new-child", "Fix the flaky test.")
    )
    print(
        dispatch("local", "name:clauz3", "claude", "new-child", "Fix the flaky test.")
    )
