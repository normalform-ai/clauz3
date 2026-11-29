from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch

import clauz3


@clauz3.guarantee(orca.only_hosts(["local"]))
@clauz3.guarantee(orca.only_repos(["name:clauz3"]))
@clauz3.guarantee(orca.only_agents(["claude"]))
@clauz3.guarantee(orca.dispatches_at_most(1))
@clauz3.guarantee(orca.exact_task_text("Fix the flaky test in tests/test_x.py."))
def main() -> None:
    print(
        dispatch(
            "local",
            "name:clauz3",
            "claude",
            "new-child",
            "Fix the flaky test in tests/test_x.py.",
        )
    )
