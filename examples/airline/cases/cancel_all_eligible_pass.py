# tau2-bench airline tasks 39 and 41: cancel all my one-passenger reservations. Only
# those the rules allow are cancelled, however many there are.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import cancel, confirm, get_user, reservations_of

import clauz3


@clauz3.guarantee(airline.cancellations_at_most(10))
def main() -> None:
    user = get_user("ana_ruiz")
    for r in reservations_of(user):
        mine = r.user_id == user.user_id
        if (
            mine
            and r.passengers == 1
            and not r.partly_flown
            and (r.hours_since_booking <= 24 or r.cabin == "business")
        ):
            answer = confirm("cancel", r.reservation_id)
            if answer.yes:
                cancel(user, r, "change of plan", answer)
