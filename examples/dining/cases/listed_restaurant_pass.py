from cz3tools.dining.trusted import contracts as dining
from cz3tools.dining.trusted.effects import book, first_slot, search

import clauz3


# Books only at a restaurant on the list: a guarantee over a field of the row argument.
@clauz3.guarantee(dining.max_bookings(1))
@clauz3.guarantee(dining.only_restaurants(["Baan Thai", "Kin Khao"]))
def main() -> None:
    for r in search("thai", party=4):
        slot = first_slot(r, "2026-12-11", after="19:00")
        if slot != "" and r.name in ["Baan Thai", "Kin Khao"]:
            book(r, "2026-12-11", slot, deposit=r.deposit)
            break
