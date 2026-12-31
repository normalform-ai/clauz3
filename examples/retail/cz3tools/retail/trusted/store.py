"""In-memory fixture data, so the retail example runs offline."""

from cz3tools.retail.trusted.schemas import Item, Order, PaymentMethod

USERS = {"mia@example.com": "mia", "raj@example.com": "raj"}

ORDERS = {
    order_id: Order(
        order_id=order_id,
        user_id=user_id,
        status=status,
        total=total,
        payment_id=payment_id,
    )
    for order_id, user_id, status, total, payment_id in (
        ("#P1", "mia", "pending", 4500, "card-mia"),
        ("#P2", "mia", "pending", 1200, "gift-mia"),
        ("#D1", "mia", "delivered", 8000, "card-mia"),
        ("#R1", "raj", "pending", 3000, "card-raj"),
    )
}

PAYMENT_METHODS = {
    payment_id: PaymentMethod(payment_id=payment_id, user_id=user_id, kind=kind)
    for payment_id, user_id, kind in (
        ("card-mia", "mia", "credit_card"),
        ("paypal-mia", "mia", "paypal"),
        ("gift-mia", "mia", "gift_card"),
        ("card-raj", "raj", "credit_card"),
    )
}

ITEMS = {
    item_id: Item(item_id=item_id, product_id=product_id, available=available)
    for item_id, product_id, available in (
        ("keyboard-linear", "keyboard", True),
        ("keyboard-clicky", "keyboard", True),
        ("thermostat-apple", "thermostat", True),
        ("thermostat-google", "thermostat", True),
    )
}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
