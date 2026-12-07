import clauz3


class Attendee(clauz3.Row):
    name: str
    email: str


class Meeting(clauz3.Row):
    id: str
    title: str
