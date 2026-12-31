# tau-bench airline, "Modify flight": any cabin but basic economy can change flights.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import (
    change_flight,
    confirm,
    get_reservation,
    get_user,
)

import clauz3


@clauz3.guarantee(airline.only_reservations(["OLDECO"]))
@clauz3.guarantee(airline.cancellations_at_most(0))
def main() -> None:
    user = get_user("ana_ruiz")
    r = get_reservation("OLDECO")
    if r.user_id == user.user_id and r.cabin != "basic_economy":
        answer = confirm("change", r.reservation_id)
        if answer.yes:
            change_flight(user, r, "FL202", answer)
