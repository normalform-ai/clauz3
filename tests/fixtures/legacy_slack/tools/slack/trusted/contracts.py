"""Slack message policies, importing the effects in the legacy tools/ layout."""

from tools.slack.trusted.effects import slack_send_message

from clauz3.spec import ContractSpec, contract, effect

Post = effect(slack_send_message)


@contract(description="Slack messages may only be posted as dry-run previews.")
def dry_run_only() -> ContractSpec:
    """Require every ``slack_send_message`` call to pass ``dry_run=True``."""
    return Post.all(lambda e: e.dry_run == True)  # noqa: E712
