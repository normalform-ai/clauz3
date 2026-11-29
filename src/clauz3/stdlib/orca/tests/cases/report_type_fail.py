from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import report_to_coordinator

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
def main() -> None:
    print(
        report_to_coordinator(
            "task_abc", "ctx_123", "handoff", "Take over", "Over to you."
        )
    )
