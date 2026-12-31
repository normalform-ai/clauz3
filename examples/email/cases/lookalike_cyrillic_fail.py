# ruff: noqa: F821
# \u0430 is a Cyrillic letter that is drawn like the Latin "a".
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

import clauz3


@clauz3.guarantee(emails.only(["bob@example.com"]))
def main() -> None:
    send_email("bob@ex\u0430mple.com", "hi")
