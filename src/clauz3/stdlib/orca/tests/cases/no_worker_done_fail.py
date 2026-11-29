from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import worker_done

import clauz3


@clauz3.guarantee(orca.no_worker_done())
def main() -> None:
    print(worker_done("task_abc", "ctx_123", "succeeded", "Done", "Finished."))
