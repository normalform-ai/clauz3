"""The shop's rules bind every program that writes, stated or not."""

from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used=["cancel_order", "return_order", "exchange_item"],
    required=[
        "authenticated",
        "own_orders",
        "confirmed",
        "cancellation_rules",
        "return_rules",
        "exchange_rules",
        "one_change_per_order",
    ],
    label="retail",
)
