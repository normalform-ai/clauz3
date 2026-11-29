from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.only_hosts(["lab-box"]))
@clauz3.guarantee(orca.only_repos(["id:abc123"]))
def main() -> None:
    print(dispatch("lab-box", "id:abc123", "codex", "new-top-level", "Fix it."))
