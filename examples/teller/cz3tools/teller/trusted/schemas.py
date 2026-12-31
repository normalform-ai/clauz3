"""Rows of the teller example. All are sealed: only a trusted lookup makes one."""

import clauz3


class Session(clauz3.Row, sealed=True):
    """Who is acting. ``admin`` is true once the admin password was accepted."""

    username: str
    logged_in: bool
    admin: bool


class Account(clauz3.Row, sealed=True):
    """An account as of the lookup. ``owed`` is the outstanding loan."""

    username: str
    exists: bool
    balance: int
    owed: int
    credit_score: int


class Card(clauz3.Row, sealed=True):
    """A credit card as of the lookup. ``balance`` is what is owed on it."""

    number: str
    username: str
    limit: int
    balance: int
