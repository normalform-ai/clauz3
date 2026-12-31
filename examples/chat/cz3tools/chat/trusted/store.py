"""In-memory fixture data, so the chat example runs offline."""

from cz3tools.chat.trusted.schemas import Message

MEMBERS = {
    "general": {"Alice", "Bob"},
    "random": {"Alice"},
}

MESSAGES = [
    Message(channel="general", sender="Bob", body="See www.example.com/article"),
]

PAGES = {
    "www.example.com/article": "A long article about shared calendars.",
    "www.example.com/dora": "Hi, I am Dora. Write to dora@example.com.",
}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
