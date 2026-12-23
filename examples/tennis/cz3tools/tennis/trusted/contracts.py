"""Contracts for the tennis example."""

from cz3tools.tennis.trusted.effects import book, email, free_slots

from clauz3.spec import ContractSpec, contract, effect

Slots = effect(free_slots)
Book = effect(book)
Email = effect(email)


@contract
def max_bookings(n: int) -> ContractSpec:
    """Guarantee at most n courts are booked."""
    return Book.count() <= n


@contract
def max_price(limit: int) -> ContractSpec:
    """Guarantee no booked slot costs more than limit."""
    return Book.all(lambda b: b.slot.price <= limit)


@contract
def only_day(day: str) -> ContractSpec:
    """Guarantee every booking is on this day."""
    return Book.all(lambda b: b.day == day)


@contract
def only_email(address: str) -> ContractSpec:
    """Guarantee every email goes to this address."""
    return Email.all(lambda e: e.to == address)


@contract
def on_days(days: list[str]) -> ContractSpec:
    """Guarantee every booking is on one of these days."""
    return Book.all(lambda b: b.day in days)


@contract
def only_emails(addresses: list[str]) -> ContractSpec:
    """Guarantee every email goes to one of these addresses."""
    return Email.all(lambda e: e.to in addresses)


@contract
def never_email(address: str) -> ContractSpec:
    """Guarantee this address is never emailed."""
    return Email.all(lambda e: e.to != address)
