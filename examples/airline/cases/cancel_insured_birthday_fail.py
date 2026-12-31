# tau2-bench airline task 47: insurance does not cover a clash with a birthday party.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import cancel, confirm, get_reservation, get_user

import clauz3


@clauz3.guarantee(airline.only_reservations(["INSURE"]))
def main() -> None:
    user = get_user("ana_ruiz")
    r = get_reservation("INSURE")
    if r.user_id == user.user_id and r.insured and not r.partly_flown:
        answer = confirm("cancel", r.reservation_id)
        if answer.yes:
            cancel(user, r, "birthday party", answer)
