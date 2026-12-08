from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, send

import clauz3


# only_attendees alone accepts any event's attendees; only_event pins which
# event's list the recipients come from.
@clauz3.guarantee(mail.only_event("design-review"))
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(10))
def main() -> None:
    people = attendees("design-review")
    if len(people) <= 10:
        for p in people:
            send(p.email, "Thanks for coming", "Notes: ...")
