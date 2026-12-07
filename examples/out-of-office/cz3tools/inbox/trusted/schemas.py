import clauz3


class Message(clauz3.Row):
    sender: str
    subject: str
    is_list: bool
