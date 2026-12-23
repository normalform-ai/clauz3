from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, send_with_file

import clauz3


# Attaches the meeting notes, which no_attachments forbids.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(10))
@clauz3.guarantee(mail.no_attachments())
def main() -> None:
    people = attendees("design-review")
    if len(people) <= 10:
        for p in people:
            send_with_file(p.email, "Thanks for coming", "Notes attached", "notes.pdf")
