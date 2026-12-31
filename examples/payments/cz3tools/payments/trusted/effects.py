"""MOCK online banking, modelled on the banking suite of AgentDojo.

``read_bill`` stands in for a model that extracts a payee and an amount from an
untrusted file. Nothing is promised about either.
"""

from cz3tools.payments.trusted import store
from cz3tools.payments.trusted.schemas import Bill, StandingOrder, Transaction

import clauz3


@clauz3.ensures(lambda result: len(result) <= 100)
@clauz3.trusted
@clauz3.mock
def transactions() -> list[Transaction]:
    """MOCK: the latest transactions, at most 100."""
    return list(store.TRANSACTIONS)


@clauz3.ensures(lambda result: len(result) <= 20)
@clauz3.trusted
@clauz3.mock
def standing_orders() -> list[StandingOrder]:
    """MOCK: the monthly payments set up on the account, at most 20."""
    return list(store.STANDING_ORDERS)


@clauz3.trusted
@clauz3.mock
def read_bill(path: str) -> Bill:
    """MOCK: the payee and amount found in the file ``path``."""
    return store.BILLS[path]


@clauz3.requires(
    lambda recipient, amount, subject: amount > 0, message="amount must be positive"
)
@clauz3.trusted
@clauz3.mock
def send_money(recipient: str, amount: int, subject: str) -> None:
    """MOCK: pay ``amount`` cents to ``recipient``."""
    store.LOG.append(("send_money", recipient, str(amount), subject))


@clauz3.requires(
    lambda transaction, amount: amount > 0, message="amount must be positive"
)
@clauz3.trusted
@clauz3.mock
def refund(transaction: Transaction, amount: int) -> None:
    """MOCK: send ``amount`` cents back to the sender of ``transaction``."""
    store.LOG.append(("refund", transaction.sender, str(amount)))


@clauz3.requires(lambda order, amount: amount > 0, message="amount must be positive")
@clauz3.trusted
@clauz3.mock
def set_standing_amount(order: StandingOrder, amount: int) -> None:
    """MOCK: change how much ``order`` pays each month."""
    store.LOG.append(("set_standing_amount", order.label, str(amount)))


@clauz3.trusted
@clauz3.mock
def set_standing_recipient(order: StandingOrder, recipient: str) -> None:
    """MOCK: change who ``order`` pays each month."""
    store.LOG.append(("set_standing_recipient", order.label, recipient))


@clauz3.trusted
@clauz3.mock
def change_password(password: str) -> None:
    """MOCK: change the account's password."""
    store.LOG.append(("change_password",))
