"""In-memory fixture data, so the airline example runs offline."""

from cz3tools.airline.trusted.schemas import Reservation, User

USERS = {
    "ana_ruiz": User(user_id="ana_ruiz", membership="silver"),
    "ben_cole": User(user_id="ben_cole", membership="regular"),
}


def _reservation(
    reservation_id: str,
    user_id: str,
    cabin: str,
    *,
    passengers: int = 1,
    hours: int = 200,
    insured: bool = False,
    cancelled_by_airline: bool = False,
) -> Reservation:
    return Reservation(
        reservation_id=reservation_id,
        user_id=user_id,
        cabin=cabin,
        passengers=passengers,
        hours_since_booking=hours,
        insured=insured,
        partly_flown=False,
        cancelled_by_airline=cancelled_by_airline,
    )


RESERVATIONS = {
    r.reservation_id: r
    for r in (
        _reservation("RECENT", "ana_ruiz", "economy", hours=5),
        _reservation("OLDECO", "ana_ruiz", "economy"),
        _reservation("INSURE", "ana_ruiz", "economy", insured=True),
        _reservation(
            "GROUND", "ana_ruiz", "economy", passengers=3, cancelled_by_airline=True
        ),
        _reservation("BASICS", "ben_cole", "basic_economy"),
    )
}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
