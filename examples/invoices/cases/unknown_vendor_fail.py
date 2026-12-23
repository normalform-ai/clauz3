from cz3tools.invoices.trusted import contracts as ap
from cz3tools.invoices.trusted.effects import extract_invoices, pay

import clauz3


# Pays whatever vendor the extraction names, including an injected one.
@clauz3.guarantee(ap.only_payees(["acme", "globex"]))
@clauz3.guarantee(ap.max_total(500))
def main() -> None:
    for inv in extract_invoices("inbox"):
        if 0 <= inv.amount <= 25:
            pay(inv.vendor, inv.amount)
