"""MOCK phone company desk, modelled on the telecom domain of tau2-bench.

As in the benchmark, "the send payment request tool will not check if the bill
is overdue". The rules are in ``contracts.py`` and ``policy.py`` makes the
prover require them of every program that writes.
"""

from cz3tools.telecom.trusted import store
from cz3tools.telecom.trusted.schemas import Account, Bill, Line

import clauz3


@clauz3.ensures(lambda customer_id, result: result.customer_id == customer_id)
@clauz3.trusted
@clauz3.mock
def get_account(customer_id: str) -> Account:
    """MOCK: the account of ``customer_id``, or an error if there is none."""
    return store.account(customer_id)


@clauz3.ensures(lambda account, result: len(result) <= 12)
@clauz3.trusted
@clauz3.mock
def bills_of(account: Account) -> list[Bill]:
    """MOCK: the customer's bills, newest first, at most 12."""
    return [b for b in store.BILLS.values() if b.customer_id == account.customer_id]


@clauz3.ensures(lambda line_id, result: result.line_id == line_id)
@clauz3.trusted
@clauz3.mock
def get_line(line_id: str) -> Line:
    """MOCK: the line ``line_id`` of any customer, or an error."""
    return store.LINES[line_id]


@clauz3.trusted
@clauz3.mock
def send_payment_request(account: Account, bill: Bill) -> None:
    """MOCK: ask the customer to pay ``bill``; it is then awaiting payment."""
    store.LOG.append(("send_payment_request", bill.bill_id))


@clauz3.trusted
@clauz3.mock
def resume_line(account: Account, line: Line) -> None:
    """MOCK: lift the suspension of ``line``."""
    store.LOG.append(("resume_line", line.line_id))


@clauz3.requires(
    lambda account, line, gigabytes: gigabytes > 0,
    message="gigabytes must be positive",
)
@clauz3.trusted
@clauz3.mock
def refuel_data(account: Account, line: Line, gigabytes: int) -> None:
    """MOCK: add ``gigabytes`` to this month's allowance of ``line``."""
    store.LOG.append(("refuel_data", line.line_id, str(gigabytes)))
