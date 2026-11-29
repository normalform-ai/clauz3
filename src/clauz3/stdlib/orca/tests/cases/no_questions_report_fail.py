from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import report_to_coordinator

import clauz3


@clauz3.guarantee(orca.no_questions())
def main() -> None:
    print(
        report_to_coordinator(
            "task_abc", "ctx_123", "question", "Docs?", "Should I update the docs?"
        )
    )
