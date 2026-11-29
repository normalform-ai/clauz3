from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import reply_to_coordinator

import clauz3


@clauz3.guarantee(orca.no_replies())
def main() -> None:
    print(reply_to_coordinator("task_abc", "ctx_123", "msg_9", "Yes."))
