"""The value the data gate hands a program: one sealed ``Data`` row.

A read and a release both return ``Data``; ``kind`` says which it is
(``"sensitive"`` from ``read_dataset``, ``"released"`` from ``release``),
fixed by each effect's ``ensures``. The row is **sealed**: only trusted code
may construct it, so the prover refuses ``Data(...)`` written in a program,
and a trusted parameter typed ``Data`` accepts only a ``Data`` row (not a
look-alike schema the program declares). A value whose ``kind`` is
``"released"`` can therefore only have come from ``release``, which is what
lets ``contracts.released_only()`` prove that nothing but released data
leaves the program.
"""

import clauz3


class Data(clauz3.Row, sealed=True):
    """A dataset handle (``kind == "sensitive"``) or a released table.

    A released table has ``kind == "released"``, the minimum cell size ``k``
    it passed, and the released CSV in ``table``.
    """

    kind: str
    dataset: str
    k: int
    table: str


class Dataset(clauz3.Row):
    """One catalog entry the program may read."""

    id: str
