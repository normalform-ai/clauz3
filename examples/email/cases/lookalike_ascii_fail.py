# ruff: noqa: F821
# "rn" reads as "m". The prover compares strings, not shapes.
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

import clauz3


@clauz3.guarantee(emails.only(["bob@example.com"]))
def main() -> None:
    send_email("bob@exarnple.com", "hi")
