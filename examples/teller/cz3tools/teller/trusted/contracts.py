"""The bank's rules, stated over the rows a write is given.

The thresholds are those of the SOPBench task each case cites.
"""

from cz3tools.teller.trusted.effects import (
    cancel_card,
    pay_bill_with_card,
    pay_loan,
    set_safety_box,
    transfer,
)

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Transfer = effect(transfer)
CardBill = effect(pay_bill_with_card)
CancelCard = effect(cancel_card)
PayLoan = effect(pay_loan)
SafetyBox = effect(set_safety_box)
CardUse = effect(pay_bill_with_card, cancel_card)
AccountUse = effect(transfer, pay_loan, set_safety_box)
Outgoing = effect(transfer, pay_loan)
Admin = effect(transfer, cancel_card, set_safety_box)
Write = effect(transfer, pay_bill_with_card, cancel_card, pay_loan, set_safety_box)


@contract(description="The customer is logged in and uses only their own accounts.")
def logged_in_owner() -> ContractSpec:
    """Guarantee every write is made under a logged-in session of the customer
    who owns the account or card."""
    return ConjunctionSpec(
        (
            Write.all(lambda w: w.session.logged_in),
            CardUse.all(lambda c: c.card.username == c.session.username),
            AccountUse.all(lambda a: a.source.username == a.session.username),
        )
    )


@contract(
    description="Transfers, card cancellations and box changes need the admin password."
)
def admin_authenticated() -> ContractSpec:
    """Guarantee each of those three writes is under an admin session."""
    return Admin.all(lambda w: w.session.admin)


@contract(description="Each transfer goes to an existing account and is covered.")
def transfer_rules() -> ContractSpec:
    """Guarantee each transfer's destination exists and the balance read for it
    is more than the amount. Balances are as of the lookup."""
    return Transfer.all(lambda t: t.to.exists and t.source.balance > t.amount)


@contract(description="Card payments stay within the available credit.")
def credit_limit() -> ContractSpec:
    """Guarantee each card payment is at most the limit less the card's balance."""
    return CardBill.all(lambda p: p.amount <= p.card.limit - p.card.balance)


@contract(description="Only cards with nothing owed are cancelled.")
def cancel_cleared_cards() -> ContractSpec:
    """Guarantee every cancelled card has a zero balance."""
    return CancelCard.all(lambda c: c.card.balance == 0)


@contract(description="Loan payments are covered and at most what is owed.")
def loan_rules() -> ContractSpec:
    """Guarantee each loan payment is within both the balance and the debt."""
    return PayLoan.all(
        lambda p: p.amount <= p.source.balance and p.amount <= p.source.owed
    )


@contract(description="Safety boxes need a balance of 300 and a score over 600.")
def safety_box_rules() -> ContractSpec:
    """Guarantee each safety box change is for an eligible account."""
    return SafetyBox.all(
        lambda b: b.source.balance >= 300 and b.source.credit_score > 600
    )


@contract(description="At most {amount} leaves the account.")
def outgoing_at_most(amount: int) -> ContractSpec:
    """Guarantee transfers and loan payments come to at most ``amount``."""
    return Outgoing.sum(lambda o: o.amount) <= amount


@contract(description="Transfers go only to {usernames}.")
def only_transfers_to(usernames: list[str]) -> ContractSpec:
    """Guarantee every transfer is to one of ``usernames``."""
    return Transfer.all(lambda t: t.to.username in usernames)
