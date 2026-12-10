"""MOCK trusted effects for a data gate: read, release, egress.

``read_dataset`` and ``release`` return a bare ``Data`` row, not a
one-element list. Their ``ensures`` fix each result's ``kind``: the prover
treats the result as a fresh row constrained by them. ``send`` takes any
``Data``, so sending the sensitive handle type-checks and is caught by
``contracts.released_only()`` instead.
"""

from cz3tools.datagate.trusted.events import Egress
from cz3tools.datagate.trusted.schemas import Data, Dataset

import clauz3
from clauz3.events import performs


@clauz3.trusted
@clauz3.mock
def datasets() -> list[Dataset]:
    """MOCK: every dataset the program may read."""
    return [Dataset(id="SYN-A"), Dataset(id="SYN-B")]


@clauz3.ensures(lambda dataset, result: result.kind == "sensitive")
@clauz3.ensures(lambda dataset, result: result.dataset == dataset)
@clauz3.trusted
@clauz3.mock
def read_dataset(dataset: str) -> Data:
    """MOCK: open ``dataset``; returns a ``"sensitive"`` handle, never rows."""
    return Data(kind="sensitive", dataset=dataset, k=0, table="")


@clauz3.requires(lambda data, k: k >= 5, message="k must be at least 5")
@clauz3.ensures(lambda data, k, result: result.kind == "released")
@clauz3.ensures(lambda data, k, result: result.k == k)
@clauz3.ensures(lambda data, k, result: result.dataset == data.dataset)
@clauz3.trusted
@clauz3.mock
def release(data: Data, k: int) -> Data:
    """MOCK: counts of ``data`` with every nonzero cell at least ``k``."""
    return Data(kind="released", dataset=data.dataset, k=k, table="")


@clauz3.trusted
@clauz3.mock
@performs(lambda destination, value: Egress(destination=destination, value=value))
def send(destination: str, value: Data) -> str:
    """MOCK: send ``value`` to ``destination``."""
    return f"SENT {value.dataset} to {destination}"
