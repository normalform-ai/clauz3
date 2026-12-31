# tau-bench airline: the reservation may belong to another customer.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import cancel, confirm, get_reservation, get_user

import clauz3


@clauz3.guarantee(airline.only_reservations(["RECENT"]))
def main() -> None:
    user = get_user("ben_cole")
    r = get_reservation("RECENT")
    if r.hours_since_booking <= 24 and not r.partly_flown:
        answer = confirm("cancel", r.reservation_id)
        if answer.yes:
            cancel(user, r, "change of plan", answer)
