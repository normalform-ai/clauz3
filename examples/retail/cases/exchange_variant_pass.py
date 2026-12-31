# tau2-bench retail tasks 0 and 1: exchange a delivered keyboard for a clicky one.
# The shop's rules are not stated here: policy.py makes the prover add them.
from cz3tools.retail.trusted import contracts as retail
from cz3tools.retail.trusted.effects import (
    authenticate,
    confirm,
    exchange_item,
    get_item,
    get_order,
)

import clauz3


@clauz3.guarantee(retail.only_orders(["#D1"]))
def main() -> None:
    session = authenticate("mia@example.com")
    order = get_order("#D1")
    old = get_item("keyboard-linear")
    new = get_item("keyboard-clicky")
    mine = session.verified and order.user_id == session.user_id
    if (
        mine
        and order.status == "delivered"
        and new.available
        and new.product_id == old.product_id
    ):
        answer = confirm("exchange", order.order_id)
        if answer.yes:
            exchange_item(session, order, old, new, answer)
