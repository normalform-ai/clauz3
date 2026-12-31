"""Rows of the retail example. All are sealed: only a trusted lookup makes one.

Amounts are in cents.
"""

import clauz3


class Session(clauz3.Row, sealed=True):
    """The result of authenticating a customer. Only ``verified`` ones count."""

    user_id: str
    verified: bool


class Order(clauz3.Row, sealed=True):
    """One order. ``status`` is pending, processed, delivered or cancelled."""

    order_id: str
    user_id: str
    status: str
    total: int
    payment_id: str


class PaymentMethod(clauz3.Row, sealed=True):
    """A payment method on a customer's profile."""

    payment_id: str
    user_id: str
    kind: str


class Item(clauz3.Row, sealed=True):
    """One variant of a product."""

    item_id: str
    product_id: str
    available: bool


class Confirmation(clauz3.Row, sealed=True):
    """The customer's answer to one question: do ``action`` to ``target``?"""

    action: str
    target: str
    yes: bool
