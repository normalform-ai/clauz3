from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch, read_result

import clauz3


@clauz3.guarantee(orca.exact_task_text("Fix the flaky test."))
def main() -> None:
    print(
        dispatch(
            "local",
            "name:clauz3",
            "claude",
            "new-child",
            "Fix the flaky test. " + read_result("ctx_123"),
        )
    )
