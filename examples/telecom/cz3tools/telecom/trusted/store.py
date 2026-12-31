"""In-memory fixture data, so the telecom example runs offline."""

from cz3tools.telecom.trusted.schemas import Account, Bill, Line

BILLS = {
    b.bill_id: b
    for b in (
        Bill(bill_id="B1", customer_id="C1", status="overdue", amount=6500),
        Bill(bill_id="B2", customer_id="C1", status="paid", amount=6500),
        Bill(bill_id="B3", customer_id="C2", status="paid", amount=4000),
    )
}

LINES = {
    line.line_id: line
    for line in (
        Line(line_id="L1", customer_id="C1", status="active", contract_ended=False),
        Line(line_id="L2", customer_id="C2", status="suspended", contract_ended=False),
        Line(line_id="L3", customer_id="C2", status="suspended", contract_ended=True),
    )
}


def account(customer_id: str) -> Account:
    """Count the customer's bills by status."""
    statuses = [b.status for b in BILLS.values() if b.customer_id == customer_id]
    if not statuses:
        raise KeyError(customer_id)
    return Account(
        customer_id=customer_id,
        overdue_bills=statuses.count("overdue"),
        awaiting_bills=statuses.count("awaiting payment"),
    )


#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
