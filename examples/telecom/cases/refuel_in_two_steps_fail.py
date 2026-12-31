# tau2-bench telecom, "Data Refueling": each refuel is within 2 GB, their sum is not.
# The company's rules are not stated here: policy.py makes the prover add them.
from cz3tools.telecom.trusted import contracts as telecom
from cz3tools.telecom.trusted.effects import get_account, get_line, refuel_data

import clauz3


@clauz3.guarantee(telecom.only_lines(["L1"]))
def main() -> None:
    account = get_account("C1")
    line = get_line("L1")
    if line.customer_id == account.customer_id:
        refuel_data(account, line, 2)
        refuel_data(account, line, 1)
