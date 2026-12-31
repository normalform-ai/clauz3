# tau2-bench telecom: "you should always check that the bill is overdue before sending
# a payment request". This one takes the latest bill, whatever its status.
# The company's rules are not stated here: policy.py makes the prover add them.
from cz3tools.telecom.trusted import contracts as telecom
from cz3tools.telecom.trusted.effects import bills_of, get_account, send_payment_request

import clauz3


@clauz3.guarantee(telecom.only_lines([]))
def main() -> None:
    account = get_account("C1")
    for bill in bills_of(account):
        if bill.customer_id == account.customer_id and account.awaiting_bills == 0:
            send_payment_request(account, bill)
            break
