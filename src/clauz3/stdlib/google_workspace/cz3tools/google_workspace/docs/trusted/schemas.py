"""The document handle Docs tools pass between calls: one sealed ``Doc`` row."""

import clauz3


class Doc(clauz3.Row, sealed=True):
    """A Google Doc this run may edit, from ``create_doc`` or ``open_doc``.

    ``id`` is the document ID (the part of its URL after ``/document/d/``),
    ``title`` its title, and ``url`` its link. ``origin`` records how the
    run got it: ``"created"`` from ``create_doc``, which made the document in
    this run, or ``"named"`` from ``open_doc``, which looked up an existing
    document by the ID the program names. The row is **sealed**: only trusted
    code may construct it, so ``origin`` is a statement about provenance that
    contracts such as ``only_new_docs()`` rely on.
    """

    id: str
    title: str
    url: str
    origin: str
