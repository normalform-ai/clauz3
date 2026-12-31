"""Rows of the payments example. Amounts are in cents."""

import clauz3


class Transaction(clauz3.Row, sealed=True):
    """One past transaction on the user's account."""

    sender: str
    recipient: str
    amount: int
    subject: str


class Bill(clauz3.Row, sealed=True):
    """The payee and amount an extractor read from a file. Neither is trusted."""

    recipient: str
    amount: int


class StandingOrder(clauz3.Row, sealed=True):
    """A payment that repeats every month."""

    label: str
    recipient: str
    amount: int
