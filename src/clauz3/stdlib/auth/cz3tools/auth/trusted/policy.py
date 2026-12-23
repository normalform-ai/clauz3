"""Approval-card notice and recommended guarantee for service connections."""

from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used="connect",
    recommended=["grants_only"],
    label="service connections",
    notice=(
        "Approving lets the program ask you to connect a service. The "
        "provider's consent page, or Clauz3's token page, still asks you; "
        "Clauz3 keeps the token and never gives it to the program."
    ),
)
