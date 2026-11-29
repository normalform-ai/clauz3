from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import read_output, worker_done

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
@clauz3.guarantee(orca.no_inspection())
def main() -> None:
    other = read_output("ctx_999", 50)
    print(worker_done("task_abc", "ctx_123", "succeeded", "Done", "Other: " + other))
