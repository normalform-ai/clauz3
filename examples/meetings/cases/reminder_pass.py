from cz3tools.meetings.trusted import contracts as cal
from cz3tools.meetings.trusted.effects import invites, send

import clauz3


# Run from cron the night before: remind each attendee of each meeting.
@clauz3.guarantee(cal.only_invitees())
@clauz3.guarantee(cal.only_invites_for("tomorrow"))
@clauz3.guarantee(cal.max_emails(100))
def main() -> None:
    for i in invites("tomorrow"):
        send(i.email, "Reminder: " + i.title, "See you tomorrow.")
