from cz3tools.dining.trusted import contracts as dining
from cz3tools.dining.trusted.effects import book, first_slot, search

import clauz3


# Forgets the list: the first restaurant with a slot may be any restaurant.
@clauz3.guarantee(dining.max_bookings(1))
@clauz3.guarantee(dining.only_restaurants(["Baan Thai", "Kin Khao"]))
def main() -> None:
    for r in search("thai", party=4):
        slot = first_slot(r, "2026-12-11", after="19:00")
        if slot != "":
            book(r, "2026-12-11", slot, deposit=r.deposit)
            break
