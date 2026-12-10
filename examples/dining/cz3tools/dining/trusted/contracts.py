"""Contracts for the dining example."""

from cz3tools.dining.trusted.effects import book

from clauz3.spec import ContractSpec, contract, effect

Book = effect(book)


@contract
def max_bookings(n: int) -> ContractSpec:
    """Guarantee at most n tables are booked."""
    return Book.count() <= n


@contract
def max_deposit(limit: int) -> ContractSpec:
    """Guarantee no booking authorises a deposit above limit."""
    return Book.all(lambda b: b.deposit <= limit)


@contract
def only_on(date: str) -> ContractSpec:
    """Guarantee every booking is on this date."""
    return Book.all(lambda b: b.date == date)


@contract
def only_restaurants(names: list[str]) -> ContractSpec:
    """Guarantee every booking is at one of these restaurants.

    ``b.r`` is the booked ``Restaurant`` row, so the predicate reads its field.
    """
    return Book.all(lambda b: b.r.name in names)
