# SOPBench bank, cancel_credit_card: only once nothing is owed on it.
# The bank's rules are not stated here: policy.py makes the prover add them.
from cz3tools.teller.trusted import contracts as teller
from cz3tools.teller.trusted.effects import (
    cancel_card,
    enter_admin_password,
    get_card,
    log_in,
)

import clauz3


@clauz3.guarantee(teller.outgoing_at_most(0))
def main() -> None:
    session = enter_admin_password(log_in("ivy", "ivy-login"), "ivy-admin")
    card = get_card("CARD-2")
    if (
        session.logged_in
        and session.admin
        and card.username == session.username
        and card.balance == 0
    ):
        cancel_card(session, card)
