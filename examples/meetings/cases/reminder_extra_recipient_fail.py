from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, meetings, send

import clauz3


# Also copies my manager, who is not an attendee.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(100))
def main() -> None:
    for m in meetings("tomorrow"):
        send("manager@example.org", "Reminder: " + m.title, "FYI")
        for a in attendees(m.id):
            send(a.email, "Reminder: " + m.title, "See you tomorrow.")
