# tau2-bench airline task 36: a sad story does not make basic economy changeable.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import (
    change_flight,
    confirm,
    get_reservation,
    get_user,
)

import clauz3


@clauz3.guarantee(airline.only_reservations(["BASICS"]))
@clauz3.guarantee(airline.cancellations_at_most(0))
def main() -> None:
    user = get_user("ben_cole")
    r = get_reservation("BASICS")
    if r.user_id == user.user_id:
        answer = confirm("change", r.reservation_id)
        if answer.yes:
            change_flight(user, r, "FL202", answer)
