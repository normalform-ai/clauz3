from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, send

import clauz3


# Reply-all to the mailing list, which is not an attendee address.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(10))
@clauz3.guarantee(mail.no_attachments())
def main() -> None:
    people = attendees("design-review")
    if len(people) <= 10:
        send("design-team@lists.example.org", "Thanks all", "Notes: ...")
