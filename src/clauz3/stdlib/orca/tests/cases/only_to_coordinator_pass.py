from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import reply_to_coordinator, worker_done

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
@clauz3.guarantee(orca.only_task("task_abc", "ctx_123"))
@clauz3.guarantee(orca.protocol_messages_at_most(2))
def main() -> None:
    print(reply_to_coordinator("task_abc", "ctx_123", "msg_9", "Yes, the tests pass."))
    print(
        worker_done(
            "task_abc",
            "ctx_123",
            "succeeded",
            "Fixed the flaky test",
            "Committed abc123 on my branch.",
        )
    )
