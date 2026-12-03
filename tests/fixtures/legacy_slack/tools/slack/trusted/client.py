"""Slack Web API helpers (reduced fixture: no network access)."""


class SlackError(RuntimeError):
    """A Slack API call failed."""


def resolve_channel_id(channel: str) -> str:
    """The id of ``#channel``; this fixture never calls Slack."""
    raise SlackError(f"cannot resolve {channel} without Slack")
