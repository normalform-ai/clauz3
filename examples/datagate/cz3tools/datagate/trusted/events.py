"""What the data gate's tools do, as events contracts are stated over.

``Egress`` carries the egressed value itself, a ``Data`` row, so a contract
can read its fields: ``Egress.all(lambda e: e.value.kind == "released")``.
"""

from cz3tools.datagate.trusted.schemas import Data

from clauz3.events import Event


class Egress(Event):
    """``value`` is sent to ``destination``."""

    destination: str
    value: Data
