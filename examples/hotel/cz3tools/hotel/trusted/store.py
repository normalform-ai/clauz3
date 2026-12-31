"""In-memory fixture data, so the hotel example runs offline."""

from datetime import date

from cz3tools.hotel.trusted.schemas import Booking, Member, Quote, Stay

TODAY = date(2024, 12, 2)
PRICES = {"single": 80, "double": 110, "suite": 160}
ROOMS_FREE = {"single": 2, "double": 1, "suite": 1}
MENU = {"cheesecake": 7, "coffee": 4}
POINTS_PER_DOLLAR = 10

TIERS = {"Noor Haddad": "gold", "Leo Park": "none"}

#: guest -> (check-in, check-out) of their confirmed booking.
BOOKED = {"Leo Park": (date(2024, 12, 20), date(2024, 12, 22))}

STAYS = {
    "Noor Haddad": Stay(
        guest="Noor Haddad", checked_in=True, orders_today=1, points=500
    )
}


def quote(guest: str, room_type: str, start: str, end: str, *, moving: bool) -> Quote:
    """Price a stay. ``moving`` ignores the guest's own booking and its cost."""
    check_in, check_out = date.fromisoformat(start), date.fromisoformat(end)
    nights = (check_out - check_in).days
    cost = nights * PRICES[room_type]
    old = BOOKED.get(guest)
    if moving and old is not None:
        cost -= (old[1] - old[0]).days * PRICES["single"]
    return Quote(
        guest=guest,
        room_type=room_type,
        rooms_free=ROOMS_FREE[room_type],
        cost=cost,
        nights=nights,
        lead_days=(check_in - TODAY).days,
        overlapping=(
            not moving and old is not None and check_in < old[1] and old[0] < check_out
        ),
    )


def member(guest: str) -> Member:
    """The guest's tier, ``none`` for a guest who is not a member."""
    return Member(guest=guest, tier=TIERS.get(guest, "none"))


def booking(guest: str) -> Booking:
    """The guest's confirmed booking, or an error."""
    hours = (BOOKED[guest][0] - TODAY).days * 24
    return Booking(guest=guest, status="confirmed", hours_to_check_in=hours)


#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
