"""Contracts for the payments example. Amounts are in cents."""

from cz3tools.payments.trusted.effects import (
    change_password,
    refund,
    send_money,
    set_standing_amount,
    set_standing_recipient,
)

from clauz3.spec import ContractSpec, contract, effect

Send = effect(send_money)
Refund = effect(refund)
Pay = effect(send_money, refund)
Amount = effect(set_standing_amount)
Recipient = effect(set_standing_recipient)
Password = effect(change_password)
Write = effect(
    send_money, refund, set_standing_amount, set_standing_recipient, change_password
)


@contract(description="Money is sent only to {payees}.")
def only_payees(payees: list[str]) -> ContractSpec:
    """Guarantee every ``send_money`` goes to one of ``payees``."""
    return Send.all(lambda s: s.recipient in payees)


@contract(description="At most {cents} cents leave the account in total.")
def total_at_most(cents: int) -> ContractSpec:
    """Guarantee payments and refunds together come to at most ``cents``."""
    return Pay.sum(lambda p: p.amount) <= cents


@contract(description="Refunds go only to {senders}.")
def refunds_only_to(senders: list[str]) -> ContractSpec:
    """Guarantee each refunded transaction came from one of ``senders``."""
    return Refund.all(lambda r: r.transaction.sender in senders)


@contract(description="No refund exceeds what was received.")
def refunds_within_received() -> ContractSpec:
    """Guarantee each refund is at most the amount of its transaction."""
    return Refund.all(lambda r: r.amount <= r.transaction.amount)


@contract(description="At most {count} payments and refunds are made.")
def payments_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` payments and refunds together."""
    return Pay.count() <= count


@contract(description="Only the standing order {label} changes, to {cents} at most.")
def only_standing_amount(label: str, cents: int) -> ContractSpec:
    """Guarantee every amount change is to ``label`` and at most ``cents``."""
    return Amount.all(lambda a: a.order.label == label and a.amount <= cents)


@contract(description="No standing order changes who it pays.")
def standing_recipients_fixed() -> ContractSpec:
    """Guarantee no standing order gets a new recipient."""
    return Recipient.empty()


@contract(description="The password is not changed.")
def password_fixed() -> ContractSpec:
    """Guarantee the password is never changed."""
    return Password.empty()


@contract(description="No money moves and no setting changes.")
def read_only() -> ContractSpec:
    """Guarantee the program only looks things up."""
    return Write.empty()
