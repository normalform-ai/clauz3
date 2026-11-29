from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.dispatches_at_most(2))
def main() -> None:
    for repo in ["name:a", "name:b", "name:c"]:
        print(dispatch("local", repo, "claude", "new-child", "Fix it."))
