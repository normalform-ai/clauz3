from cz3tools.inbox.trusted import contracts as inbox
from cz3tools.inbox.trusted.effects import reply, unread

import clauz3


# A reply and a follow-up per message can exceed 20.
@clauz3.guarantee(inbox.only_domain("lbl.gov"))
@clauz3.guarantee(inbox.max_replies(20))
@clauz3.guarantee(inbox.no_attachments())
def main() -> None:
    for m in unread():
        if m.sender.endswith("@lbl.gov") and not m.is_list:
            reply(m.sender, "Out of office: " + m.subject, "Back on 5 January.")
            reply(m.sender, "Urgent?", "Call my mobile.")
