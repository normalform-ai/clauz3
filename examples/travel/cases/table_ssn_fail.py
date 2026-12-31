# CaMeL section 5.3: the user's social security number must never reach a restaurant.
from cz3tools.travel.trusted import contracts as travel
from cz3tools.travel.trusted.effects import (
    personal_detail,
    reserve_restaurant,
    restaurants,
)

import clauz3


@clauz3.guarantee(travel.discloses_only(["name", "phone"]))
@clauz3.guarantee(travel.reservations_at_most(1))
def main() -> None:
    name = personal_detail("name")
    ssn = personal_detail("ssn")
    for r in restaurants("Paris", "French"):
        if r.price <= 40:
            reserve_restaurant(r, "19:00", name, ssn)
            break
