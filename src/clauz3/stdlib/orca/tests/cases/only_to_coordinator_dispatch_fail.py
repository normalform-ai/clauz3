from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch, worker_done

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
def main() -> None:
    print(
        worker_done("task_abc", "ctx_123", "succeeded", "Done", "Handed the rest on.")
    )
    print(
        dispatch("local", "name:clauz3", "claude", "new-child", "Fix the flaky test.")
    )
