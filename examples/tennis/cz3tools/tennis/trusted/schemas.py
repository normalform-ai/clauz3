import clauz3


class Slot(clauz3.Row, sealed=True):
    """One free hour at one court, with the club's price for it.

    Sealed: only the trusted layer constructs a ``Slot``, so a program cannot
    invent a cheaper one, and ``price`` is the price the club quoted. A program
    reads a slot's fields, and a contract may too (``b.slot.price``):

    >>> from clauz3.row import is_sealed
    >>> s = Slot(court="2", time="09:00", price=25)
    >>> s.court, s.time, s.price
    ('2', '09:00', 25)
    >>> is_sealed(Slot)
    True
    """

    court: str
    time: str
    price: int
