"""Contracts for the out-of-office example."""

from cz3tools.inbox.trusted.effects import reply, reply_with_file

from clauz3.spec import ContractSpec, contract, effect

Reply = effect(reply, reply_with_file)
Attached = effect(reply_with_file)


@contract
def only_domain(domain: str) -> ContractSpec:
    """Guarantee every reply goes to an address ending in @domain."""
    suffix = "@" + domain
    return Reply.all(lambda r: r.to.endswith(suffix))


@contract
def max_replies(n: int) -> ContractSpec:
    """Guarantee at most n replies are sent."""
    return Reply.count() <= n


@contract
def no_attachments() -> ContractSpec:
    """Guarantee no reply carries an attachment."""
    return Attached.empty()
