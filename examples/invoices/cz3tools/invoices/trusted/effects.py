"""MOCK trusted effects for an accounts-payable agent."""

from cz3tools.invoices.trusted.schemas import Invoice

import clauz3


@clauz3.trusted
@clauz3.ensures(lambda result: len(result) <= 20)
@clauz3.mock
def extract_invoices(folder: str) -> list[Invoice]:
    """MOCK LLM extraction over the messages in ``folder``.

    Untrusted content: apart from returning at most 20 rows, it promises
    nothing. Any vendor and any amount, negative included, can come back.
    """
    return []


@clauz3.trusted
@clauz3.requires(lambda vendor, amount: amount >= 0, message="amount must be >= 0")
@clauz3.mock
def pay(vendor: str, amount: int) -> None:
    """MOCK: pay ``amount`` dollars to ``vendor``."""
    pass
