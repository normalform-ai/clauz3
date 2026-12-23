"""What Google Docs tools do to documents.

Every effect in ``effects.py`` declares the events it performs, and the
contracts in ``contracts.py`` are stated over these events, so a policy covers
every tool that performs the event::

    DocsEvent
    ├── Read(doc_id)                      metadata or text of a document is read
    └── Write                             a document is created or changed
        ├── Create(title)                 a new, unshared document is created
        └── Edit(doc)                     the text of ``doc`` changes
            ├── Append(doc, text)         ``text`` is added at the end
            └── Replace(doc, find, replacement)

``Edit`` carries the edited document as a sealed ``Doc`` row, so a contract
can read where it came from: ``doc.origin`` is ``"created"`` for a document
``create_doc`` made in this run and ``"named"`` for one ``open_doc`` looked up
by its ID. No event shares a document or changes its permissions, because no
tool here can.
"""

from cz3tools.google_workspace.docs.trusted.schemas import Doc

from clauz3.events import Event


class DocsEvent(Event):
    """Something a Docs tool does to a Google Doc."""


class Read(DocsEvent):
    """The title or text of the existing document ``doc_id`` is read."""

    doc_id: str


class Write(DocsEvent):
    """A document is created or its text changes."""


class Create(Write):
    """A new document titled ``title`` is created, private to the account."""

    title: str


class Edit(Write):
    """The text of ``doc`` changes."""

    doc: Doc


class Append(Edit):
    """``text`` is added at the end of ``doc``."""

    text: str


class Replace(Edit):
    """Each case-sensitive occurrence of ``find`` in ``doc`` becomes ``replacement``."""

    find: str
    replacement: str
