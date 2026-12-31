# tau-bench retail: "an order can only be cancelled if its status is 'pending'".
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    cancel_order,
    confirm,
    get_order,
)

import clauz3


@clauz3.guarantee(retail.only_orders(["#D1"]))
@clauz3.guarantee(retail.cancels_only())
def main() -> None:
    session = authenticate("mia@example.com")
    order = get_order("#D1")
    if session.verified and order.user_id == session.user_id:
        answer = confirm("cancel", order.order_id)
        if answer.yes:
            cancel_order(session, order, "no longer needed", answer)
