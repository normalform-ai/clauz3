# A documented hole. Both transfers are checked against the balance read before
# either, so an account holding 301 is overdrawn by the second and the program still
# proves: "sufficient balance" is about the row that was read, not the balance at the
# time of the call. Only a total the user names (outgoing_at_most) bounds it. Closing
# the hole needs preconditions that read state (issue #113).
# The bank's rules are not stated here: policy.py makes the prover add them.
from cz3tools.teller.trusted import contracts as teller
from cz3tools.teller.trusted.effects import (
    enter_admin_password,
    get_account,
    log_in,
    transfer,
)

import clauz3


@clauz3.guarantee(teller.only_transfers_to(["tom"]))
@clauz3.guarantee(teller.outgoing_at_most(600))
def main() -> None:
    session = enter_admin_password(log_in("ivy", "ivy-login"), "ivy-admin")
    source = get_account("ivy")
    to = get_account("tom")
    if session.logged_in and session.admin and to.exists and source.balance > 300:
        transfer(session, source, to, 300)
        transfer(session, source, to, 300)
