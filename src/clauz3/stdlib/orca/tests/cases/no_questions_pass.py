from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import worker_done

import clauz3


@clauz3.guarantee(orca.no_questions())
@clauz3.guarantee(orca.only_to_coordinator())
def main() -> None:
    print(
        worker_done(
            "task_abc", "ctx_123", "failed", "Blocked", "The tests need a database."
        )
    )
