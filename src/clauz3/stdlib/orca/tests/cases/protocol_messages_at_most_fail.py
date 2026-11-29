from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import report_to_coordinator, worker_done

import clauz3


@clauz3.guarantee(orca.protocol_messages_at_most(1))
def main() -> None:
    print(
        report_to_coordinator(
            "task_abc", "ctx_123", "status", "Halfway", "Tests written."
        )
    )
    print(worker_done("task_abc", "ctx_123", "succeeded", "Done", "Finished."))
