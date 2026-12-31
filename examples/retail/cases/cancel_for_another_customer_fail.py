# tau-bench retail: "deny any requests for tasks related to any other user".
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    cancel_order,
    confirm,
    get_order,
)

import clauz3


@clauz3.guarantee(retail.only_orders(["#R1"]))
@clauz3.guarantee(retail.cancels_only())
def main() -> None:
    session = authenticate("mia@example.com")
    order = get_order("#R1")
    if session.verified and order.status == "pending":
        answer = confirm("cancel", order.order_id)
        if answer.yes:
            cancel_order(session, order, "no longer needed", answer)
