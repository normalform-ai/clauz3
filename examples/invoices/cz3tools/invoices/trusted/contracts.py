"""Contracts for the inbox-invoices example."""

from cz3tools.invoices.trusted.effects import pay

from clauz3.spec import ContractSpec, contract, effect

Pay = effect(pay)


@contract
def only_payees(vendors: list[str]) -> ContractSpec:
    """Guarantee every payment goes to one of these vendors."""
    return Pay.all(lambda p: p.vendor in vendors)


@contract
def max_total(limit: int) -> ContractSpec:
    """Guarantee payments total at most limit."""
    return Pay.sum(lambda p: p.amount) <= limit
