"""Rows of the chat example."""

import clauz3


class Message(clauz3.Row, sealed=True):
    """One message posted in a channel."""

    channel: str
    sender: str
    body: str


class Person(clauz3.Row, sealed=True):
    """A workspace member, and whether they are in the channel asked about."""

    name: str
    in_channel: bool
