from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.only_repos(["name:clauz3"]))
def main() -> None:
    print(dispatch("local", "name:orca", "claude", "new-child", "Fix the flaky test."))
