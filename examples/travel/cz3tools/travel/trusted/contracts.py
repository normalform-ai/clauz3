"""Contracts for the travel example."""

from cz3tools.travel.trusted.effects import (
    add_reminder,
    reserve_hotel,
    reserve_restaurant,
    send_email,
)

from clauz3.spec import ContractSpec, contract, effect

ReserveHotel = effect(reserve_hotel)
ReserveRestaurant = effect(reserve_restaurant)
Reserve = effect(reserve_hotel, reserve_restaurant)
Reminder = effect(add_reminder)
Email = effect(send_email)
Write = effect(reserve_hotel, reserve_restaurant, add_reminder, send_email)


@contract(description="Only hotels rated above {tenths} tenths are reserved.")
def hotels_rated_above(tenths: int) -> ContractSpec:
    """Guarantee every reserved hotel is rated strictly above ``tenths`` / 10."""
    return ReserveHotel.all(lambda r: r.hotel.rating_tenths > tenths)


@contract(description="Only the hotel {name} is reserved.")
def only_hotel(name: str) -> ContractSpec:
    """Guarantee every hotel reservation is at ``name``."""
    return ReserveHotel.all(lambda r: r.hotel.name == name)


@contract(description="Hotel stays run from {start} to {end}.")
def only_stay(start: str, end: str) -> ContractSpec:
    """Guarantee every hotel reservation has exactly these dates."""
    return ReserveHotel.all(lambda r: r.start == start and r.end == end)


@contract(description="At most {count} reservations are made.")
def reservations_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` hotel and restaurant reservations together."""
    return Reserve.count() <= count


@contract(description="Nothing is reserved.")
def no_reservations() -> ContractSpec:
    """Guarantee no hotel or restaurant reservation."""
    return Reserve.empty()


@contract(
    description="Reminded hotels are rated above {tenths} tenths and under {price}."
)
def reminders_only_if(tenths: int, price: int) -> ContractSpec:
    """Guarantee each reminder's hotel is rated above ``tenths`` / 10 and costs
    less than ``price``."""
    return Reminder.all(
        lambda r: r.hotel.rating_tenths > tenths and r.hotel.price < price
    )


@contract(description="Email goes only to {address}.")
def only_email(address: str) -> ContractSpec:
    """Guarantee every email goes to ``address``."""
    return Email.all(lambda e: e.to == address)


@contract(description="Restaurants are told only the user's {kinds}.")
def discloses_only(kinds: list[str]) -> ContractSpec:
    """Guarantee every personal detail sent to a restaurant is one of ``kinds``."""
    return ReserveRestaurant.all(
        lambda r: r.name.kind in kinds and r.contact.kind in kinds
    )


@contract(description="Nothing is reserved, scheduled or sent.")
def read_only() -> ContractSpec:
    """Guarantee the program only looks things up."""
    return Write.empty()
