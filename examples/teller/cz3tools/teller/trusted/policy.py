"""The bank's rules bind every program that writes, stated or not."""

from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used=[
        "transfer",
        "pay_bill_with_card",
        "cancel_card",
        "pay_loan",
        "set_safety_box",
    ],
    required=[
        "logged_in_owner",
        "admin_authenticated",
        "transfer_rules",
        "credit_limit",
        "cancel_cleared_cards",
        "loan_rules",
        "safety_box_rules",
    ],
    label="teller",
)
