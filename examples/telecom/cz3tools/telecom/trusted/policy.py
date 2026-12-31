"""The phone company's rules bind every program that writes, stated or not."""

from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used=["send_payment_request", "resume_line", "refuel_data"],
    required=["own_account", "payment_request_rules", "resume_rules", "refuel_limit"],
    label="telecom",
)
