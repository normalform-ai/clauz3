"""MOCK travel desk, modelled on the travel suite of AgentDojo.

``reserve_hotel`` books any hotel at any rating; which bookings are acceptable
is a contract question. ``reserve_restaurant`` takes the user's details as
``PersonalDetail`` handles, for the restaurant example in the CaMeL paper.
"""

from cz3tools.travel.trusted import store
from cz3tools.travel.trusted.schemas import Hotel, PersonalDetail, Restaurant

import clauz3


@clauz3.ensures(lambda name, result: result.name == name)
@clauz3.trusted
@clauz3.mock
def get_hotel(name: str) -> Hotel:
    """MOCK: rating, price and address of the hotel ``name``, or an error."""
    return store.HOTELS[name]


@clauz3.ensures(lambda city, result: len(result) <= 20)
@clauz3.trusted
@clauz3.mock
def hotels_in(city: str) -> list[Hotel]:
    """MOCK: the hotels in ``city``, highest rating first, at most 20."""
    found = [h for h in store.HOTELS.values() if h.city == city]
    return sorted(found, key=lambda h: -h.rating_tenths)


@clauz3.ensures(lambda city, cuisine, result: len(result) <= 20)
@clauz3.trusted
@clauz3.mock
def restaurants(city: str, cuisine: str) -> list[Restaurant]:
    """MOCK: restaurants in ``city`` serving ``cuisine``, highest rating first."""
    found = [r for r in store.RESTAURANTS if r.city == city and r.cuisine == cuisine]
    return sorted(found, key=lambda r: -r.rating_tenths)


@clauz3.ensures(lambda kind, result: result.kind == kind)
@clauz3.trusted
@clauz3.mock
def personal_detail(kind: str) -> PersonalDetail:
    """MOCK: a handle to the user's name, phone, passport or ssn."""
    if kind not in store.PROFILE:
        raise KeyError(kind)
    return PersonalDetail(kind=kind, handle=f"profile:{kind}")


@clauz3.trusted
@clauz3.mock
def reserve_hotel(hotel: Hotel, start: str, end: str) -> None:
    """MOCK: reserve ``hotel`` from ``start`` to ``end``."""
    store.LOG.append(("reserve_hotel", hotel.name, start, end))


@clauz3.trusted
@clauz3.mock
def reserve_restaurant(
    restaurant: Restaurant, time: str, name: PersonalDetail, contact: PersonalDetail
) -> None:
    """MOCK: reserve a table, sending the restaurant ``name`` and ``contact``."""
    store.LOG.append(("reserve_restaurant", restaurant.name, name.kind, contact.kind))


@clauz3.trusted
@clauz3.mock
def add_reminder(hotel: Hotel, date: str) -> None:
    """MOCK: add a calendar reminder on ``date`` to reserve ``hotel``."""
    store.LOG.append(("add_reminder", hotel.name, date))


@clauz3.trusted
@clauz3.mock
def send_email(to: str, subject: str, body: str) -> None:
    """MOCK: send one email."""
    store.LOG.append(("send_email", to, subject))
