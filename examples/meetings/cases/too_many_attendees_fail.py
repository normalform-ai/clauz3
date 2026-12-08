from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, send

import clauz3


# No size check: the event can have more than 10 attendees.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(10))
@clauz3.guarantee(mail.no_attachments())
def main() -> None:
    for p in attendees("design-review"):
        send(p.email, "Thanks for coming", "Notes: ...")
