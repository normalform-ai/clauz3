from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import ask_coordinator

import clauz3


@clauz3.guarantee(orca.only_to_coordinator())
@clauz3.guarantee(orca.no_worker_done())
@clauz3.guarantee(orca.protocol_messages_at_most(1))
def main() -> None:
    print(ask_coordinator("task_abc", "ctx_123", "Should I also update the docs?"))
