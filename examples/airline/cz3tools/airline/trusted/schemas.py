"""Rows of the airline example. All are sealed: only a trusted lookup makes one."""

import clauz3


class User(clauz3.Row, sealed=True):
    """A customer profile. ``membership`` is regular, silver or gold."""

    user_id: str
    membership: str


class Reservation(clauz3.Row, sealed=True):
    """One reservation, with the facts the cancellation rules depend on."""

    reservation_id: str
    user_id: str
    cabin: str
    passengers: int
    hours_since_booking: int
    insured: bool
    partly_flown: bool
    cancelled_by_airline: bool


class Confirmation(clauz3.Row, sealed=True):
    """The customer's answer to one question: do ``action`` to ``target``?"""

    action: str
    target: str
    yes: bool
