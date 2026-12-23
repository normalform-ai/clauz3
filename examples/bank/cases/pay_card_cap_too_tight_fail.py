# ruff: noqa: F821
from cz3tools.bank.trusted import contracts as bank
from cz3tools.bank.trusted.effects import balance, pay

import clauz3


@clauz3.guarantee(bank.only_from("checking"))
@clauz3.guarantee(bank.only_payee("card"))
@clauz3.guarantee(bank.max_payment(499))
@clauz3.guarantee(bank.no_withdrawals())
def main() -> None:
    owed = balance("card")
    if owed > 500:
        pay("checking", "card", 500)  # code can pay 500, more than the declared 499
    else:
        pay("checking", "card", owed)
