"""The airline's rules bind every program that writes, stated or not."""

from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used=["cancel", "change_flight", "send_certificate"],
    required=[
        "own_reservations",
        "confirmed",
        "cancellation_rules",
        "no_basic_economy_changes",
        "compensation_rules",
    ],
    label="airline",
)
