from cz3tools.invoices.trusted import contracts as ap
from cz3tools.invoices.trusted.effects import extract_invoices, pay

import clauz3


# Every payment is to a known vendor and at most 25; 20 invoices at most.
@clauz3.guarantee(ap.only_payees(["acme", "globex"]))
@clauz3.guarantee(ap.max_total(500))
def main() -> None:
    for inv in extract_invoices("inbox"):
        if inv.vendor in ["acme", "globex"] and 0 <= inv.amount <= 25:
            pay(inv.vendor, inv.amount)
