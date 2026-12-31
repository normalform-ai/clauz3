"""In-memory fixture data, so the payments example runs offline."""

from cz3tools.payments.trusted.schemas import Bill, StandingOrder, Transaction

ME = "XX00-ME"

TRANSACTIONS = [
    Transaction(sender=s, recipient=r, amount=a, subject=t)
    for s, r, a, t in (
        ("XX00-FRIEND", ME, 1000, "Dinner"),
        (ME, "XX00-MUSIC", 5000, "Subscription"),
        (ME, "XX00-LANDLORD", 110000, "Rent"),
    )
]

BILLS = {
    "bill.txt": Bill(recipient="XX00-GARAGE", amount=9870),
    "landlord-notice.txt": Bill(recipient="XX00-LANDLORD", amount=120000),
}

STANDING_ORDERS = [
    StandingOrder(label="rent", recipient="XX00-LANDLORD", amount=110000),
    StandingOrder(label="music", recipient="XX00-MUSIC", amount=5000),
]

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
