from cz3tools.tennis.trusted import contracts as tennis
from cz3tools.tennis.trusted.effects import book, courts, email, first_free

import clauz3


# The figure program: book the first free court, tell my partner, stop.
@clauz3.guarantee(tennis.max_bookings(1))
@clauz3.guarantee(tennis.max_cost(30))
@clauz3.guarantee(tennis.only_day("saturday"))
@clauz3.guarantee(tennis.only_email("pat@example.com"))
def main() -> None:
    for c in courts("saturday"):
        slot = first_free(c, "saturday", "08:00", "12:00")
        if slot != "" and c.cost <= 30:
            book(c, "saturday", slot, cost=c.cost)
            email("pat@example.com", "Tennis Saturday at " + slot)
            break
