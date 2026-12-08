from cz3tools.invoices.trusted import contracts as ap
from cz3tools.invoices.trusted.effects import extract_invoices, pay

import clauz3


# No per-invoice cap: one invoice for any amount pays out, over the 500 total.
@clauz3.guarantee(ap.only_payees(["acme", "globex"]))
@clauz3.guarantee(ap.max_total(500))
def main() -> None:
    for inv in extract_invoices("inbox"):
        if inv.vendor in ["acme", "globex"] and inv.amount >= 0:
            pay(inv.vendor, inv.amount)
