# ruff: noqa: F821
# ``from clauz3 import guarantee as g`` names the same decorator, so this
# guarantee is checked and refutes the program.
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

from clauz3 import guarantee as g


@g(emails.none())
def main() -> None:
    send_email("bob@example.com", "hi")
