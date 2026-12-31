"""MOCK hotel desk, modelled on the hotel domain of SOPBench.

SOPBench varies the limits (booking window, longest stay, change deadline) from
task to task, so they are arguments of contracts a program states, not rules in
a ``policy.py``. The write effects check nothing.
"""

from cz3tools.hotel.trusted import store
from cz3tools.hotel.trusted.schemas import Booking, Member, Quote, Stay, Tray

import clauz3


@clauz3.ensures(lambda guest, room_type, start, end, result: result.guest == guest)
@clauz3.trusted
@clauz3.mock
def quote_stay(guest: str, room_type: str, start: str, end: str) -> Quote:
    """MOCK: price and availability of a new stay for ``guest``."""
    return store.quote(guest, room_type, start, end, moving=False)


@clauz3.ensures(lambda guest, room_type, start, end, result: result.guest == guest)
@clauz3.trusted
@clauz3.mock
def quote_change(guest: str, room_type: str, start: str, end: str) -> Quote:
    """MOCK: the same for moving the guest's booking; ``cost`` is the extra cost
    and ``overlapping`` ignores the booking being moved."""
    return store.quote(guest, room_type, start, end, moving=True)


@clauz3.ensures(lambda guest, result: result.guest == guest)
@clauz3.trusted
@clauz3.mock
def get_member(guest: str) -> Member:
    """MOCK: the loyalty tier of ``guest``."""
    return store.member(guest)


@clauz3.ensures(lambda guest, result: result.guest == guest)
@clauz3.trusted
@clauz3.mock
def get_booking(guest: str) -> Booking:
    """MOCK: the booking of ``guest``, or an error if there is none."""
    return store.booking(guest)


@clauz3.ensures(lambda guest, result: result.guest == guest)
@clauz3.trusted
@clauz3.mock
def get_stay(guest: str) -> Stay:
    """MOCK: the current stay of ``guest``, or an error if there is none."""
    return store.STAYS[guest]


@clauz3.ensures(lambda items, result: result.items == items)
@clauz3.trusted
@clauz3.mock
def price_tray(items: str) -> Tray:
    """MOCK: price a room service order, written as names joined by commas."""
    cost = sum(store.MENU[item] for item in items.split(","))
    points = cost * store.POINTS_PER_DOLLAR
    return Tray(items=items, cost=cost, points=points, kitchen_open=True)


@clauz3.trusted
@clauz3.mock
def book_room(quote: Quote, member: Member, payment: int) -> None:
    """MOCK: book the quoted stay, charging ``payment``. ``member`` is the
    guest's loyalty record."""
    store.LOG.append(("book_room", quote.guest, quote.room_type, str(payment)))


@clauz3.trusted
@clauz3.mock
def change_booking(
    booking: Booking, quote: Quote, member: Member, payment: int
) -> None:
    """MOCK: move ``booking`` to the quoted stay, charging ``payment``."""
    store.LOG.append(("change_booking", quote.guest, quote.room_type, str(payment)))


@clauz3.trusted
@clauz3.mock
def order_with_points(stay: Stay, tray: Tray) -> None:
    """MOCK: send ``tray`` to the guest's room, paid with loyalty points."""
    store.LOG.append(("order_with_points", stay.guest, tray.items))
