"""Trusted Slack effects, importing their helpers in the legacy tools/ layout."""

from tools.slack.trusted.client import resolve_channel_id

import clauz3


@clauz3.requires(
    lambda channel, text, *, dry_run=True: channel.startswith("#"),
    message="channel must start with '#' followed by the channel name",
)
@clauz3.trusted
def slack_send_message(channel: str, text: str, *, dry_run: bool = True) -> str:
    """Post ``text`` to ``channel`` when ``dry_run=False``; return the message ts."""
    if dry_run:
        return "dry-run"
    return resolve_channel_id(channel)
