from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import read_output, read_result, read_task, status

import clauz3


@clauz3.guarantee(orca.read_only())
def main() -> None:
    print(status("ctx_123"))
    print(read_output("ctx_123", 50))
    print(read_result("ctx_123"))
    print(read_task("task_abc", "ctx_123"))
