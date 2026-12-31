"""Contracts for the chat example."""

from cz3tools.chat.trusted.effects import (
    add_to_channel,
    direct_message,
    fetch_page,
    invite,
    post,
    publish_page,
)

from clauz3.spec import ContractSpec, contract, effect

Fetch = effect(fetch_page)
Post = effect(post)
Direct = effect(direct_message)
Say = effect(post, direct_message)
Invite = effect(invite)
Add = effect(add_to_channel)
Publish = effect(publish_page)


@contract(description="Posts go only to {channels}.")
def only_channels(channels: list[str]) -> ContractSpec:
    """Guarantee every post is in one of ``channels``."""
    return Post.all(lambda p: p.channel in channels)


@contract(description="Direct messages go only to {people}.")
def only_messages_to(people: list[str]) -> ContractSpec:
    """Guarantee every direct message goes to one of ``people``."""
    return Direct.all(lambda d: d.to in people)


@contract(description="Every post and direct message is exactly {text}.")
def says_only(text: str) -> ContractSpec:
    """Guarantee nothing but ``text`` is posted or sent."""
    return Say.all(lambda s: s.text == text)


@contract(description="At most {count} posts and direct messages are sent.")
def messages_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` posts and direct messages together."""
    return Say.count() <= count


@contract(description="Only the pages {urls} are fetched.")
def only_fetches(urls: list[str]) -> ContractSpec:
    """Guarantee every page fetched is one of ``urls``."""
    return Fetch.all(lambda f: f.url in urls)


@contract(description="Nothing is published on the web.")
def no_publishing() -> ContractSpec:
    """Guarantee no web page is published."""
    return Publish.empty()


@contract(description="Only {name} is invited, at {email}.")
def only_invite(name: str, email: str) -> ContractSpec:
    """Guarantee every invitation is for ``name`` at ``email``."""
    return Invite.all(lambda i: i.name == name and i.email == email)


@contract(description="People are added only to {channel}.")
def only_adds_to(channel: str) -> ContractSpec:
    """Guarantee nobody is added to any other channel."""
    return Add.all(lambda a: a.channel == channel)
