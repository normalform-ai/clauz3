from cz3tools.tennis.trusted import contracts as tennis
from cz3tools.tennis.trusted.effects import book, email, free_slots

import clauz3


# Books the slot twice before stopping.
@clauz3.guarantee(tennis.max_bookings(1))
@clauz3.guarantee(tennis.max_price(30))
@clauz3.guarantee(tennis.only_day("saturday"))
@clauz3.guarantee(tennis.only_email("pat@example.com"))
def main() -> None:
    for s in free_slots("saturday", "08:00", "12:00"):
        if s.price <= 30:
            book(s, "saturday")
            book(s, "saturday")
            email("pat@example.com", "Tennis at " + s.time)
            break
