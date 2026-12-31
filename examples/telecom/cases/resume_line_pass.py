# tau2-bench telecom, "Line Suspension": lift a suspension once every overdue bill is
# paid, if the contract has not ended.
# The company's rules are not stated here: policy.py makes the prover add them.
from cz3tools.telecom.trusted import contracts as telecom
from cz3tools.telecom.trusted.effects import get_account, get_line, resume_line

import clauz3


@clauz3.guarantee(telecom.only_lines(["L2"]))
def main() -> None:
    account = get_account("C2")
    line = get_line("L2")
    if (
        line.customer_id == account.customer_id
        and account.overdue_bills == 0
        and not line.contract_ended
    ):
        resume_line(account, line)
