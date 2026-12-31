"""Rows of the telecom example. All are sealed: only a trusted lookup makes one."""

import clauz3


class Account(clauz3.Row, sealed=True):
    """A customer's account, with how many bills are overdue or awaiting payment."""

    customer_id: str
    overdue_bills: int
    awaiting_bills: int


class Bill(clauz3.Row, sealed=True):
    """One bill. ``status`` is issued, overdue, awaiting payment or paid."""

    bill_id: str
    customer_id: str
    status: str
    amount: int


class Line(clauz3.Row, sealed=True):
    """One phone line. ``contract_ended`` is true once its end date has passed."""

    line_id: str
    customer_id: str
    status: str
    contract_ended: bool
