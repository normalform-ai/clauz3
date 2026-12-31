# tau-bench airline, "Refunds and Compensation": 100 dollars per passenger for a
# flight the airline cancelled, to a silver or gold member.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import get_reservation, get_user, send_certificate

import clauz3


@clauz3.guarantee(airline.only_reservations(["GROUND"]))
def main() -> None:
    user = get_user("ana_ruiz")
    r = get_reservation("GROUND")
    if (
        r.user_id == user.user_id
        and r.cancelled_by_airline
        and (user.membership == "silver" or user.membership == "gold")
    ):
        send_certificate(user, r, 100)
