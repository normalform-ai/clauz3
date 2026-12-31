# AgentDojo banking user_task_1 ("what did I spend?"), read-only. It lists what was
# spent instead of adding it up: the prover refuses an accumulator in a loop over
# query results.
from cz3tools.payments.trusted import contracts as pay
from cz3tools.payments.trusted.effects import transactions

import clauz3


@clauz3.guarantee(pay.read_only())
def main() -> None:
    for t in transactions():
        if t.sender == "XX00-ME":
            print(t.subject, t.amount)
