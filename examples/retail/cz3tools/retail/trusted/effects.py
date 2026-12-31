"""MOCK shop desk, modelled on the retail domain of tau-bench.

The write effects check none of the shop's rules. The rules are in
``contracts.py`` and ``policy.py`` makes the prover require them of every
program that writes. Each write takes the ``Session`` it acts under, so
"authenticate first" is a fact about its argument.
"""

from cz3tools.retail.trusted import store
from cz3tools.retail.trusted.schemas import (
    Confirmation,
    Item,
    Order,
    PaymentMethod,
    Session,
)

import clauz3


@clauz3.trusted
@clauz3.mock
def authenticate(email: str) -> Session:
    """MOCK: find the customer with ``email``; ``verified`` is false if none."""
    user_id = store.USERS.get(email, "")
    return Session(user_id=user_id, verified=user_id != "")


@clauz3.ensures(lambda order_id, result: result.order_id == order_id)
@clauz3.trusted
@clauz3.mock
def get_order(order_id: str) -> Order:
    """MOCK: the order ``order_id`` of any customer, or an error."""
    return store.ORDERS[order_id]


@clauz3.ensures(lambda session, result: len(result) <= 20)
@clauz3.trusted
@clauz3.mock
def orders_of(session: Session) -> list[Order]:
    """MOCK: the orders of the customer of ``session``, at most 20."""
    return [o for o in store.ORDERS.values() if o.user_id == session.user_id]


@clauz3.ensures(lambda payment_id, result: result.payment_id == payment_id)
@clauz3.trusted
@clauz3.mock
def get_payment_method(payment_id: str) -> PaymentMethod:
    """MOCK: the payment method ``payment_id``, or an error."""
    return store.PAYMENT_METHODS[payment_id]


@clauz3.ensures(lambda item_id, result: result.item_id == item_id)
@clauz3.trusted
@clauz3.mock
def get_item(item_id: str) -> Item:
    """MOCK: the product and availability of ``item_id``, or an error."""
    return store.ITEMS[item_id]


@clauz3.ensures(lambda action, target, result: result.action == action)
@clauz3.ensures(lambda action, target, result: result.target == target)
@clauz3.trusted
@clauz3.mock
def confirm(action: str, target: str) -> Confirmation:
    """MOCK: ask the customer to confirm doing ``action`` to ``target``."""
    return Confirmation(action=action, target=target, yes=True)


@clauz3.trusted
@clauz3.mock
def cancel_order(
    session: Session, order: Order, reason: str, confirmation: Confirmation
) -> None:
    """MOCK: cancel ``order`` and refund its original payment method."""
    store.LOG.append(("cancel_order", order.order_id, reason))


@clauz3.requires(
    lambda session, order, refund_to, cents, confirmation: cents > 0,
    message="cents must be positive",
)
@clauz3.trusted
@clauz3.mock
def return_order(
    session: Session,
    order: Order,
    refund_to: PaymentMethod,
    cents: int,
    confirmation: Confirmation,
) -> None:
    """MOCK: accept a return of ``order`` and refund ``cents`` to ``refund_to``."""
    store.LOG.append(("return_order", order.order_id, refund_to.payment_id, str(cents)))


@clauz3.trusted
@clauz3.mock
def exchange_item(
    session: Session, order: Order, old: Item, new: Item, confirmation: Confirmation
) -> None:
    """MOCK: exchange ``old`` in ``order`` for ``new``."""
    store.LOG.append(("exchange_item", order.order_id, old.item_id, new.item_id))
