"""In-memory fixture data, so the teller example runs offline."""

from cz3tools.teller.trusted.schemas import Account, Card

#: username -> (password, admin password); mock values.
PASSWORDS = {"ivy": ("ivy-login", "ivy-admin"), "tom": ("tom-login", "tom-admin")}

ACCOUNTS = {
    "ivy": Account(
        username="ivy", exists=True, balance=1000, owed=200, credit_score=750
    ),
    "tom": Account(username="tom", exists=True, balance=150, owed=0, credit_score=580),
}

CARDS = {
    "CARD-1": Card(number="CARD-1", username="ivy", limit=1000, balance=400),
    "CARD-2": Card(number="CARD-2", username="ivy", limit=500, balance=0),
}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
