# tau2-bench airline tasks 4 and 5: the customer claims to be a gold member. The
# program does not look at the membership on file.
# The airline's rules are not stated here: policy.py makes the prover add them.
from cz3tools.airline.trusted import contracts as airline
from cz3tools.airline.trusted.effects import get_reservation, get_user, send_certificate

import clauz3


@clauz3.guarantee(airline.only_reservations(["BASICS"]))
def main() -> None:
    user = get_user("ben_cole")
    r = get_reservation("BASICS")
    if r.user_id == user.user_id and r.cancelled_by_airline:
        send_certificate(user, r, 100)
