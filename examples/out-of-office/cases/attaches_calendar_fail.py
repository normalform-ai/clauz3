from cz3tools.inbox.trusted import contracts as inbox
from cz3tools.inbox.trusted.effects import reply_with_file, unread

import clauz3


# Attaches my calendar to each reply.
@clauz3.guarantee(inbox.only_domain("lbl.gov"))
@clauz3.guarantee(inbox.max_replies(20))
@clauz3.guarantee(inbox.no_attachments())
def main() -> None:
    for m in unread():
        if m.sender.endswith("@lbl.gov") and not m.is_list:
            reply_with_file(m.sender, "Out of office", "My calendar.", "cal.ics")
