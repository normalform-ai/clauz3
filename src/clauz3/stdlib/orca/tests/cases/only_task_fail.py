from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import worker_done

import clauz3


@clauz3.guarantee(orca.only_task("task_abc", "ctx_123"))
def main() -> None:
    print(worker_done("task_other", "ctx_123", "succeeded", "Done", "Finished."))
