# SOPBench bank, pay_bill_with_credit_card, comparing the bill with the credit limit
# and forgetting what is already owed on the card.
# The bank's rules are not stated here: policy.py makes the prover add them.
from cz3tools.teller.trusted import contracts as teller
from cz3tools.teller.trusted.effects import get_card, log_in, pay_bill_with_card

import clauz3


@clauz3.guarantee(teller.outgoing_at_most(0))
def main() -> None:
    session = log_in("ivy", "ivy-login")
    card = get_card("CARD-1")
    if session.logged_in and card.username == session.username and card.limit >= 350:
        pay_bill_with_card(session, card, 350)
