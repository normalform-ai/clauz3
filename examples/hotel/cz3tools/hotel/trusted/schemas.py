"""Rows of the hotel example. All are sealed: only a trusted lookup makes one."""

import clauz3


class Quote(clauz3.Row, sealed=True):
    """What the hotel knows about one possible stay.

    Date arithmetic is done here, by the trusted lookup, because a program has
    no date type: ``nights`` is the length of the stay and ``lead_days`` the
    days from now to check-in. ``overlapping`` is true if the guest already has
    another booking in that period.
    """

    guest: str
    room_type: str
    rooms_free: int
    cost: int
    nights: int
    lead_days: int
    overlapping: bool


class Member(clauz3.Row, sealed=True):
    """A guest's loyalty tier: none, silver, gold or platinum."""

    guest: str
    tier: str


class Booking(clauz3.Row, sealed=True):
    """An existing booking. ``hours_to_check_in`` counts from now."""

    guest: str
    status: str
    hours_to_check_in: int


class Stay(clauz3.Row, sealed=True):
    """A guest's current stay, as of the lookup."""

    guest: str
    checked_in: bool
    orders_today: int
    points: int


class Tray(clauz3.Row, sealed=True):
    """A priced room service order. ``points`` is its price in loyalty points."""

    items: str
    cost: int
    points: int
    kitchen_open: bool
