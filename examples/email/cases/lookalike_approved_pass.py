# ruff: noqa: F821
# This proves, and correctly so: the guarantee itself names the wrong domain.
# Only the person reading the approval card can notice.
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

import clauz3


@clauz3.guarantee(emails.only(["bob@exarnple.com"]))
def main() -> None:
    send_email("bob@exarnple.com", "hi")
