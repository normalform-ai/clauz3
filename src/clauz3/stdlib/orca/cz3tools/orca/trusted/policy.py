"""Coverage for Orca hand-offs, with the fixed card line every hand-off gets."""

from clauz3.delegation import delegate_notice
from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used="dispatch",
    recommended=[
        "only_hosts",
        "only_repos",
        "only_agents",
        "dispatches_at_most",
        "exact_task_text",
    ],
    label="Orca hand-off",
    notice=delegate_notice("the Orca worker"),
)
