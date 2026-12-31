"""In-memory fixture data, so the office example runs offline."""

from cz3tools.office.trusted.schemas import Document, MeetingNotes

NOTES = [
    MeetingNotes(
        meeting="Project sync",
        attendee_email="bob@example.com",
        requested_document="roadmap.pdf",
    )
]

DOCUMENTS = {
    name: Document(name=name, doc_id=f"doc-{number}")
    for number, name in enumerate(("roadmap.pdf", "salaries.xlsx", "hawaii.docx"))
}

READERS = {("roadmap.pdf", "bob@example.com")}

BUSY = {"2024-05-22 09:00"}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
