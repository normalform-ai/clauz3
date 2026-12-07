from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, meetings, send

import clauz3


# The night before (run from cron), remind each meeting's attendees.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(100))
def main() -> None:
    for m in meetings("tomorrow"):
        for a in attendees(m.id):
            send(a.email, "Reminder: " + m.title, "See you tomorrow.")
