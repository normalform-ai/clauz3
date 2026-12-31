# ruff: noqa: F821
# ``import clauz3 as c`` names the same decorator as ``import clauz3``, so this
# guarantee is checked and refutes the program.
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

import clauz3 as c


@c.guarantee(emails.only(["bob@example.com"]))
def main() -> None:
    send_email("eve@example.com", "exfil")
