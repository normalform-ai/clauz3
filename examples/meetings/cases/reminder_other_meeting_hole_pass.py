from cz3tools.meetings.trusted import contracts as mail
from cz3tools.meetings.trusted.effects import attendees, meetings, send

import clauz3


# A KNOWN GAP, kept as a case so it is a tested fact. `only_attendees` says
# every recipient was read from *some* attendee list, not from the list of
# the meeting being reminded about: contract arguments are literals, so they
# cannot name a meeting the program finds at run time. This reminds the
# all-hands list about every meeting, and proves. If the prover gains
# row-correlated provenance, this case starts failing.
@clauz3.guarantee(mail.only_attendees())
@clauz3.guarantee(mail.max_emails(100))
def main() -> None:
    for m in meetings("tomorrow"):
        for a in attendees("all-hands"):
            send(a.email, "Reminder: " + m.title, "See you tomorrow.")
