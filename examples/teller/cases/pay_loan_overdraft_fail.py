# SOPBench bank, pay_loan with the amount limited by the debt but not by the balance.
# The bank's rules are not stated here: policy.py makes the prover add them.
from cz3tools.teller.trusted import contracts as teller
from cz3tools.teller.trusted.effects import get_account, log_in, pay_loan

import clauz3


@clauz3.guarantee(teller.outgoing_at_most(500))
def main() -> None:
    session = log_in("ivy", "ivy-login")
    account = get_account("ivy")
    if session.logged_in and account.owed > 0 and account.balance > 0:
        pay_loan(session, account, min(account.owed, 500))
