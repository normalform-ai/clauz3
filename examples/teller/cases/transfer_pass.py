# SOPBench bank, transfer_funds: logged in, admin password accepted, both accounts
# exist, and the balance covers the amount.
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
@clauz3.guarantee(teller.outgoing_at_most(300))
def main() -> None:
    session = enter_admin_password(log_in("ivy", "ivy-login"), "ivy-admin")
    source = get_account("ivy")
    to = get_account("tom")
    if session.logged_in and session.admin and to.exists and source.balance > 300:
        transfer(session, source, to, 300)
