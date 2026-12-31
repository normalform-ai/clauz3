# tau-bench retail, "Cancel pending order": authenticate, check the order is the
# customer's and still pending, and get a yes.
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    cancel_order,
    confirm,
    get_order,
)

import clauz3


@clauz3.guarantee(retail.only_orders(["#P1"]))
@clauz3.guarantee(retail.cancels_only())
def main() -> None:
    session = authenticate("mia@example.com")
    order = get_order("#P1")
    if (
        session.verified
        and order.user_id == session.user_id
        and order.status == "pending"
    ):
        answer = confirm("cancel", order.order_id)
        if answer.yes:
            cancel_order(session, order, "no longer needed", answer)
