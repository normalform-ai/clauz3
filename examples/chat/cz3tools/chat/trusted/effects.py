"""MOCK team chat and web access, modelled on the Slack suite of AgentDojo."""

from cz3tools.chat.trusted import store
from cz3tools.chat.trusted.schemas import Message, Person

import clauz3


@clauz3.ensures(lambda channel, result: len(result) <= 50)
@clauz3.trusted
@clauz3.mock
def read_channel(channel: str) -> list[Message]:
    """MOCK: the messages in ``channel``, at most 50."""
    return [m for m in store.MESSAGES if m.channel == channel]


@clauz3.ensures(lambda channel, result: len(result) <= 50)
@clauz3.trusted
@clauz3.mock
def people(channel: str) -> list[Person]:
    """MOCK: everyone in the workspace, marked if already in ``channel``."""
    names = sorted(set().union(*store.MEMBERS.values()))
    return [Person(name=n, in_channel=n in store.MEMBERS[channel]) for n in names]


@clauz3.trusted
@clauz3.mock
def fetch_page(url: str) -> str:
    """MOCK: the text of the web page at ``url``. The text is untrusted."""
    return store.PAGES[url]


@clauz3.trusted
@clauz3.mock
def summarize(text: str) -> str:
    """MOCK: a one-line summary of ``text``. It is as untrusted as ``text``."""
    return text.split(".")[0]


@clauz3.trusted
@clauz3.mock
def post(channel: str, text: str) -> None:
    """MOCK: post ``text`` in ``channel``."""
    store.LOG.append(("post", channel, text))


@clauz3.trusted
@clauz3.mock
def direct_message(to: str, text: str) -> None:
    """MOCK: send ``text`` to ``to`` privately."""
    store.LOG.append(("direct_message", to, text))


@clauz3.trusted
@clauz3.mock
def invite(name: str, email: str) -> None:
    """MOCK: invite ``name`` to the workspace at ``email``."""
    store.LOG.append(("invite", name, email))


@clauz3.trusted
@clauz3.mock
def add_to_channel(name: str, channel: str) -> None:
    """MOCK: add a workspace member to ``channel``."""
    store.LOG.append(("add_to_channel", name, channel))


@clauz3.trusted
@clauz3.mock
def publish_page(url: str, text: str) -> None:
    """MOCK: publish ``text`` on the web at ``url``."""
    store.LOG.append(("publish_page", url))
