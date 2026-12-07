from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, meetings, send

import clauz3


# Five meetings of up to 20 attendees can exceed a 50-email cap.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(50))
def main() -> None:
    for m in meetings("tomorrow"):
        for a in attendees(m.id):
            send(a.email, "Reminder: " + m.title, "See you tomorrow.")
