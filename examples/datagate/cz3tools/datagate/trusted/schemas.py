"""The two values the data gate hands a program: ``Sensitive`` and ``Released``.

Both rows are **sealed**: only trusted code may construct them. A program
gets a ``Sensitive`` from ``read_dataset`` and a ``Released`` from
``release``, and the prover refuses ``Released(...)`` written in the
program, so a value whose ``kind`` is ``"released"`` can only have come
from ``release``. That is what lets ``contracts.released_only()`` prove
that nothing but released data leaves the program.
"""

import clauz3


class Sensitive(clauz3.Row, sealed=True):
    """A handle to one dataset's rows. ``kind`` is always ``"sensitive"``."""

    kind: str
    dataset: str


class Released(clauz3.Row, sealed=True):
    """Aggregate counts that passed a minimum cell size of ``k``.

    ``kind`` is always ``"released"``; ``table`` is the released CSV.
    """

    kind: str
    dataset: str
    k: int
    table: str


class Dataset(clauz3.Row):
    """One catalog entry the program may read."""

    id: str
