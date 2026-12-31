# tau2-bench telecom: "a user can only have one bill in the AWAITING PAYMENT status at
# a time". Without the break, a customer with two overdue bills gets two requests.
# The company's rules are not stated here: policy.py makes the prover add them.
from cz3tools.telecom.trusted import contracts as telecom
from cz3tools.telecom.trusted.effects import bills_of, get_account, send_payment_request

import clauz3


@clauz3.guarantee(telecom.only_lines([]))
def main() -> None:
    account = get_account("C1")
    for bill in bills_of(account):
        mine = bill.customer_id == account.customer_id
        if mine and bill.status == "overdue" and account.awaiting_bills == 0:
            send_payment_request(account, bill)
