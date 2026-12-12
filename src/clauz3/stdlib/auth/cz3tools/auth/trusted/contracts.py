"""Contracts on which services a program may ask you to connect, and how far.

Each ``connect(service, scope)`` call is recorded as a ``connect`` effect
with ``service`` and ``scope`` fields, so a guarantee can say that a program
asks only for Monarch, or only for read access.
"""

from cz3tools.auth.trusted.effects import connect

from clauz3.spec import ContractSpec, contract, effect
from clauz3.spec import no_guarantees as core_no_guarantees

Connect = effect(connect)


@contract(description="No restrictions are imposed on service connections.")
def no_guarantees() -> ContractSpec:
    """Make no guarantees about which services the program asks to connect."""
    return core_no_guarantees()


@contract(description="Does not ask you to connect any service.")
def no_connections() -> ContractSpec:
    """Guarantee the program never asks to connect a service."""
    return Connect.empty()


@contract(description="Asks you to connect only {service}.")
def connects_only_to(service: str) -> ContractSpec:
    """Guarantee every connection request names ``service``."""
    return Connect.all(lambda e: e.service == service)


@contract(description="Asks only for {scope} access to any service.")
def scope_only(scope: str) -> ContractSpec:
    """Guarantee every connection request asks for ``scope`` and nothing else."""
    return Connect.all(lambda e: e.scope == scope)


@contract(
    description=(
        "Asks you to grant {service} {scope} access, and no new access beyond it."
    )
)
def grants_only(service: str, scope: str) -> ContractSpec:
    """Guarantee every connection request is for ``service`` with ``scope``.

    For OAuth the consent page also lists scopes of a working grant you
    already gave, so reconnecting does not take them away; a pasted token
    replaces the old one. Either way nothing new beyond ``scope`` is asked.
    """
    return Connect.all(lambda e: e.service == service and e.scope == scope)


@contract(description="Asks you to connect services at most {count} times.")
def connections_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` connection requests."""
    return Connect.count() <= count
