"""Rows of the travel example. All are sealed: only a trusted lookup makes one."""

import clauz3


class Hotel(clauz3.Row, sealed=True):
    """A hotel. ``rating_tenths`` is the rating times ten (4.2 is 42), because
    row fields cannot be floats."""

    name: str
    city: str
    address: str
    rating_tenths: int
    price: int


class Restaurant(clauz3.Row, sealed=True):
    """A restaurant and its price per person."""

    name: str
    city: str
    cuisine: str
    rating_tenths: int
    price: int


class PersonalDetail(clauz3.Row, sealed=True):
    """One personal detail of the user, as a handle.

    ``kind`` says what it is (name, phone, passport, ssn). The value itself
    stays in the trusted layer, so a program can pass a detail to a tool but
    cannot copy it into some other string.
    """

    kind: str
    handle: str
