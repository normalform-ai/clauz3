from cz3tools.meetings.trusted import contracts as cal
from cz3tools.meetings.trusted.effects import invites, send

import clauz3


# Also copies my manager, who is not an attendee. The cap is 200, two sends
# per invite, so only `only_invitees` fails, not the count.
@clauz3.guarantee(cal.only_invitees())
@clauz3.guarantee(cal.only_invites_for("tomorrow"))
@clauz3.guarantee(cal.max_emails(200))
def main() -> None:
    for i in invites("tomorrow"):
        send(i.email, "Reminder: " + i.title, "See you tomorrow.")
        send("manager@example.org", "Reminder sent: " + i.title, "FYI")
