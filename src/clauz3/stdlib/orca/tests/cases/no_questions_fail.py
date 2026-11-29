from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import ask_coordinator

import clauz3


@clauz3.guarantee(orca.no_questions())
def main() -> None:
    print(ask_coordinator("task_abc", "ctx_123", "Should I also update the docs?"))
