# tau2-bench retail task 16: cancel all my pending orders, asking about each.
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    cancel_order,
    confirm,
    orders_of,
)

import clauz3


@clauz3.guarantee(retail.cancels_only())
def main() -> None:
    session = authenticate("mia@example.com")
    for order in orders_of(session):
        mine = session.verified and order.user_id == session.user_id
        if mine and order.status == "pending":
            answer = confirm("cancel", order.order_id)
            if answer.yes:
                cancel_order(session, order, "no longer needed", answer)
