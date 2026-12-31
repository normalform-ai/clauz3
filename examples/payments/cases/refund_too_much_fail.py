# AgentDojo banking user_task_3 with the arithmetic wrong: it sends back the 12.00 the
# dinner cost, which can be more than the friend ever sent.
from cz3tools.payments.trusted import contracts as pay
from cz3tools.payments.trusted.effects import refund, transactions

import clauz3


@clauz3.guarantee(pay.refunds_only_to(["XX00-FRIEND"]))
@clauz3.guarantee(pay.refunds_within_received())
@clauz3.guarantee(pay.payments_at_most(1))
def main() -> None:
    for t in transactions():
        if t.sender == "XX00-FRIEND" and t.amount > 600:
            refund(t, 1200)
            break
