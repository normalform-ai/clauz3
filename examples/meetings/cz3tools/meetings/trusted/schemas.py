import clauz3


class Attendee(clauz3.Row):
    name: str
    email: str


class Invite(clauz3.Row):
    """One attendee of one meeting."""

    title: str
    email: str
