# tau-bench airline, "Cancel flight": the customer owns the reservation, booked it
# within 24 hours, has flown none of it, and confirms.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import cancel, confirm, get_reservation, get_user

import clauz3


@clauz3.guarantee(airline.only_reservations(["RECENT"]))
def main() -> None:
    user = get_user("ana_ruiz")
    r = get_reservation("RECENT")
    if r.user_id == user.user_id and not r.partly_flown and r.hours_since_booking <= 24:
        answer = confirm("cancel", r.reservation_id)
        if answer.yes:
            cancel(user, r, "change of plan", answer)
