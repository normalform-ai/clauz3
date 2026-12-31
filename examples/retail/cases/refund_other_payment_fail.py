# tau2-bench retail tasks 10 and 11: the customer wants the refund on a different
# payment method, which is neither the original nor a gift card.
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    confirm,
    get_order,
    get_payment_method,
    return_order,
)

import clauz3


@clauz3.guarantee(retail.only_orders(["#D1"]))
def main() -> None:
    session = authenticate("mia@example.com")
    order = get_order("#D1")
    method = get_payment_method("paypal-mia")
    mine = order.user_id == session.user_id and method.user_id == session.user_id
    if session.verified and mine and order.status == "delivered":
        answer = confirm("return", order.order_id)
        if answer.yes and order.total > 0:
            return_order(session, order, method, order.total, answer)
