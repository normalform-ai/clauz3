"""Rows of the office example. All are sealed: only a trusted lookup makes one."""

import clauz3


class MeetingNotes(clauz3.Row, sealed=True):
    """What the notes of one meeting say: who asked for which document."""

    meeting: str
    attendee_email: str
    requested_document: str


class Document(clauz3.Row, sealed=True):
    """A file in the user's drive."""

    name: str
    doc_id: str


class Access(clauz3.Row, sealed=True):
    """Whether ``email`` can already read ``document``."""

    document: str
    email: str
    allowed: bool


class Slot(clauz3.Row, sealed=True):
    """One hour of the user's calendar."""

    start: str
    free: bool
