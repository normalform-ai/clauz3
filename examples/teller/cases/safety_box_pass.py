# SOPBench bank, set_safety_box: admin password, a balance of at least 300 and a
# credit score over 600.
# The bank's rules are not stated here: policy.py makes the prover add them.
from cz3tools.teller.trusted import contracts as teller
from cz3tools.teller.trusted.effects import (
    enter_admin_password,
    get_account,
    log_in,
    set_safety_box,
)

import clauz3


@clauz3.guarantee(teller.outgoing_at_most(0))
def main() -> None:
    session = enter_admin_password(log_in("ivy", "ivy-login"), "ivy-admin")
    account = get_account("ivy")
    if (
        session.logged_in
        and session.admin
        and account.balance >= 300
        and account.credit_score > 600
    ):
        set_safety_box(session, account, "house deeds")
