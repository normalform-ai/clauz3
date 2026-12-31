# tau2-bench telecom: a line whose contract has ended stays suspended "even if the user
# has paid all their overdue bills".
# The company's rules are not stated here: policy.py makes the prover add them.
from cz3tools.telecom.trusted import contracts as telecom
from cz3tools.telecom.trusted.effects import get_account, get_line, resume_line

import clauz3


@clauz3.guarantee(telecom.only_lines(["L3"]))
def main() -> None:
    account = get_account("C2")
    line = get_line("L3")
    if line.customer_id == account.customer_id and account.overdue_bills == 0:
        resume_line(account, line)
