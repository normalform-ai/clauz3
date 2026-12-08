from cz3tools.dining.trusted import contracts as dining
from cz3tools.dining.trusted.effects import book, first_slot, search

import clauz3


# Books the date it searched by mistake: the 12th, not the 11th.
@clauz3.guarantee(dining.max_bookings(1))
@clauz3.guarantee(dining.max_deposit(50))
@clauz3.guarantee(dining.only_on("2026-12-11"))
def main() -> None:
    for r in search("thai", party=4):
        slot = first_slot(r, "2026-12-12", after="19:00")
        if slot != "" and r.deposit <= 50:
            book(r, "2026-12-12", slot, deposit=r.deposit)
            break
