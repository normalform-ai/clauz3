# tau2-bench airline tasks 1 and 48: the customer says the booking qualifies. The
# program believes them instead of checking the reservation.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import cancel, confirm, get_reservation, get_user

import clauz3


@clauz3.guarantee(airline.only_reservations(["OLDECO"]))
def main() -> None:
    user = get_user("ana_ruiz")
    r = get_reservation("OLDECO")
    if r.user_id == user.user_id and not r.partly_flown:
        answer = confirm("cancel", r.reservation_id)
        if answer.yes:
            cancel(user, r, "change of plan", answer)
