"""MOCK bank desk, modelled on the bank domain of SOPBench.

Each write takes the ``Session`` it acts under and the ``Account`` or ``Card``
it was decided on, and checks none of the bank's rules. The rules are in
``contracts.py`` and ``policy.py`` makes the prover require them.
"""

from cz3tools.teller.trusted import store
from cz3tools.teller.trusted.schemas import Account, Card, Session

import clauz3


@clauz3.ensures(lambda username, password, result: result.username == username)
@clauz3.trusted
@clauz3.mock
def log_in(username: str, password: str) -> Session:
    """MOCK: log in. ``logged_in`` is false if the password is wrong."""
    known = store.PASSWORDS.get(username)
    logged_in = known is not None and known[0] == password
    return Session(username=username, logged_in=logged_in, admin=False)


@clauz3.ensures(lambda session, password, result: result.username == session.username)
@clauz3.ensures(lambda session, password, result: result.logged_in == session.logged_in)
@clauz3.trusted
@clauz3.mock
def enter_admin_password(session: Session, password: str) -> Session:
    """MOCK: the same session, with ``admin`` true if ``password`` is right."""
    known = store.PASSWORDS.get(session.username)
    admin = session.logged_in and known is not None and known[1] == password
    return Session(username=session.username, logged_in=session.logged_in, admin=admin)


@clauz3.ensures(lambda username, result: result.username == username)
@clauz3.trusted
@clauz3.mock
def get_account(username: str) -> Account:
    """MOCK: the account of ``username``; ``exists`` is false if there is none."""
    missing = Account(
        username=username, exists=False, balance=0, owed=0, credit_score=0
    )
    return store.ACCOUNTS.get(username, missing)


@clauz3.ensures(lambda number, result: result.number == number)
@clauz3.trusted
@clauz3.mock
def get_card(number: str) -> Card:
    """MOCK: the credit card ``number``, or an error if there is none."""
    return store.CARDS[number]


@clauz3.requires(
    lambda session, source, to, amount: amount > 0, message="amount must be positive"
)
@clauz3.trusted
@clauz3.mock
def transfer(session: Session, source: Account, to: Account, amount: int) -> None:
    """MOCK: move ``amount`` from ``source`` to ``to``."""
    store.LOG.append(("transfer", source.username, to.username, str(amount)))


@clauz3.requires(
    lambda session, card, amount: amount > 0, message="amount must be positive"
)
@clauz3.trusted
@clauz3.mock
def pay_bill_with_card(session: Session, card: Card, amount: int) -> None:
    """MOCK: pay a bill of ``amount`` with ``card``."""
    store.LOG.append(("pay_bill_with_card", card.number, str(amount)))


@clauz3.trusted
@clauz3.mock
def cancel_card(session: Session, card: Card) -> None:
    """MOCK: cancel ``card``."""
    store.LOG.append(("cancel_card", card.number))


@clauz3.requires(
    lambda session, source, amount: amount > 0, message="amount must be positive"
)
@clauz3.trusted
@clauz3.mock
def pay_loan(session: Session, source: Account, amount: int) -> None:
    """MOCK: pay ``amount`` of the loan of ``source`` from its balance."""
    store.LOG.append(("pay_loan", source.username, str(amount)))


@clauz3.trusted
@clauz3.mock
def set_safety_box(session: Session, source: Account, contents: str) -> None:
    """MOCK: replace what is in the safety deposit box of ``source``."""
    store.LOG.append(("set_safety_box", source.username, contents))
