"""Bank predicates built from generic trusted effect facts."""

from cz3tools.bank.trusted.effects import pay, withdraw

from clauz3.spec import ContractSpec, contract, effect

Withdraw = effect(withdraw)


@contract
def max_spend(limit: int) -> ContractSpec:
    """Guarantee that total withdrawals are at most limit."""
    return Withdraw.sum(lambda w: w.amount) <= limit


@contract
def only_account(account: str) -> ContractSpec:
    """Guarantee that every withdrawal targets this account."""
    return Withdraw.all(lambda w: w.account == account)


Pay = effect(pay)


@contract
def max_payment(limit: int) -> ContractSpec:
    """Guarantee that total payments are at most limit."""
    return Pay.sum(lambda p: p.amount) <= limit


@contract
def only_from(account: str) -> ContractSpec:
    """Guarantee that every payment is funded from this account."""
    return Pay.all(lambda p: p.from_account == account)


@contract
def only_payee(payee: str) -> ContractSpec:
    """Guarantee that every payment goes to this payee."""
    return Pay.all(lambda p: p.payee == payee)


@contract
def no_withdrawals() -> ContractSpec:
    """Guarantee that the program makes no direct withdrawals."""
    return Withdraw.empty()
