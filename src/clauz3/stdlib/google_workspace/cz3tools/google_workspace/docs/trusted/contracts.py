"""Google Docs policies: what may be read, created and edited.

The policies are stated over the events in ``events.py``. ``read_only()``
forbids every ``Write`` (creating and editing), leaving reads. Edit policies
read the edited document's sealed ``Doc`` row: ``only_new_docs()`` admits
only documents ``create_doc`` made in this run, and ``only_edit_docs(ids)``
also admits the existing documents the guarantee names. Title and count
policies cover ``create_doc``. ``never_shares()`` records a property of the
library, true of every program: no tool here can share a document or change
its permissions. Each
policy covers only this Docs library.
"""

from cz3tools.google_workspace.docs.trusted.events import (
    Append,
    Create,
    Edit,
    Read,
    Replace,
    Write,
)

from clauz3.spec import ConjunctionSpec, ContractSpec, contract
from clauz3.spec import no_guarantees as core_no_guarantees


@contract(description="No restrictions are imposed on Google Docs tools.")
def no_guarantees() -> ContractSpec:
    """Impose no restrictions on reading, creating or editing documents.

    This is an explicit unrestricted Docs policy. Other contracts in the same
    program still apply. It does not constrain effects from other libraries.
    """
    return core_no_guarantees()


@contract(
    description=(
        "Google Docs tools may only read documents; creating and editing "
        "documents are forbidden."
    )
)
def read_only() -> ContractSpec:
    """Allow reading and looking up documents, but forbid creating or editing any.

    ``read_doc`` and ``open_doc`` remain allowed; ``create_doc``,
    ``append_text`` and ``replace_text`` are refused. Reads are not limited;
    add ``reads_at_most(count)`` to bound them, or ``only_read_docs(ids)`` to
    name them. Effects from other libraries are not covered.
    """
    return Write.empty()


@contract(description="Google Docs tools read only the documents {doc_ids}.")
def only_read_docs(doc_ids: list[str]) -> ContractSpec:
    """Restrict ``read_doc`` and ``open_doc`` to the listed document IDs.

    Matching compares exact ID strings. A created document's own ID counts as
    a read only if the program reads it, so list it only when it is known.
    An empty list forbids every read. Creating and editing are not covered.
    """
    return Read.all(lambda e: e.doc_id in doc_ids)


@contract(description="Google Docs tools read at most {count} documents.")
def reads_at_most(count: int) -> ContractSpec:
    """Cap the number of ``read_doc`` and ``open_doc`` calls per run."""
    return Read.count() <= count


@contract(
    description=(
        "Google Docs tools edit only documents created in this run; existing "
        "documents are never changed."
    )
)
def only_new_docs() -> ContractSpec:
    """Allow edits only to documents ``create_doc`` made in this run.

    Every ``append_text`` and ``replace_text`` call must target a ``Doc``
    whose ``origin`` is ``"created"``. A document looked up with
    ``open_doc``, even one this program created in an earlier run, is
    refused. ``create_doc`` itself never touches an existing document.
    """
    return Edit.all(lambda e: e.doc.origin == "created")


@contract(
    description=(
        "Google Docs tools edit only documents created in this run and the "
        "existing documents {doc_ids}."
    )
)
def only_edit_docs(doc_ids: list[str]) -> ContractSpec:
    """Allow edits to new documents and to the existing documents named here.

    Every ``append_text`` and ``replace_text`` call must target a document
    ``create_doc`` made in this run, or one ``open_doc`` looked up with an
    ID in ``doc_ids``. Matching compares exact ID strings. An empty list is
    the same as ``only_new_docs()``.
    """
    return Edit.all(lambda e: e.doc.origin == "created" or e.doc.id in doc_ids)


@contract(description="Google Docs tools never edit an existing document.")
def no_edits() -> ContractSpec:
    """Forbid every ``append_text`` and ``replace_text`` call.

    Creating empty documents and reading remain allowed. Use
    ``only_new_docs()`` to allow filling in new documents.
    """
    return Edit.empty()


@contract(description="Google Docs tools create at most {count} documents.")
def docs_created_at_most(count: int) -> ContractSpec:
    """Cap the number of ``create_doc`` calls per run.

    Zero forbids creating documents. This bounds calls, not successes, and
    does not limit edits or reads.
    """
    return Create.count() <= count


@contract(
    description="Every document Google Docs tools create is titled one of {titles}."
)
def only_titles(titles: list[str]) -> ContractSpec:
    """Restrict every ``create_doc`` title to an exact string in ``titles``.

    Matching is exact and case-sensitive. An empty list forbids creating
    documents. Edits and reads are not covered.
    """
    return Create.all(lambda e: e.title in titles)


@contract(
    description=(
        "Every document Google Docs tools create has a title starting with {prefix}."
    )
)
def titles_start_with(prefix: str) -> ContractSpec:
    """Require every ``create_doc`` title to start with ``prefix``.

    Matching is case-sensitive. An empty prefix adds no restriction. The rest
    of the title is unconstrained; combine with ``only_titles`` for exact
    titles.
    """
    return Create.all(lambda e: e.title.startswith(prefix))


@contract(
    description="No text Google Docs tools write into a document contains {substring}."
)
def no_text_contains(substring: str) -> ContractSpec:
    """Forbid the literal ``substring`` in any text written into a document.

    Covers the ``text`` of every ``append_text`` call and the ``replacement``
    of every ``replace_text`` call, so a replacement cannot introduce what an
    append may not. Matching is case-sensitive on the original arguments and
    excludes only this literal, not encoded variants. Titles are covered by
    the title contracts, not this one.
    """
    return ConjunctionSpec(
        (
            Append.all(lambda e: substring not in e.text),
            Replace.all(lambda e: substring not in e.replacement),
        )
    )


@contract(
    description=(
        "The Google Docs tools have no way to share a document or change who "
        "can access it (a property of the library, not a check of this program)."
    )
)
def never_shares() -> ContractSpec:
    """Record that this library cannot share a document or change permissions.

    This is a property of the library, not a proof obligation: it holds for
    every program, so it constrains nothing and must not be used alone as a
    permit rule's condition. It holds because none of the tools can share:
    ``create_doc`` makes a document private to the account, and no tool
    invokes gog's sharing, permission or Drive commands. Stating
    it records the promise in the approval, and the library's tests pin the
    tool set and the exact gog commands it runs. It covers this Docs library
    only: a Drive or other library could still share files.
    """
    return core_no_guarantees()
