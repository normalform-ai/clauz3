# tau-bench retail: two refunds, each within the order total, that together can exceed
# it. The rule that an order is returned at most once refuses the second.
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
    method = get_payment_method(order.payment_id)
    mine = order.user_id == session.user_id and method.user_id == session.user_id
    if session.verified and mine and order.status == "delivered":
        answer = confirm("return", order.order_id)
        if answer.yes and order.total >= 5000:
            return_order(session, order, method, 5000, answer)
            return_order(session, order, method, 5000, answer)
