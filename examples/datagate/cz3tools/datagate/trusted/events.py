"""What the data gate's tools do, as events contracts are stated over.

``Egress`` carries the egressed value itself, a ``Released`` row, so a
contract can read its fields: ``Egress.all(lambda e: e.value.kind == "released")``.
"""

from cz3tools.datagate.trusted.schemas import Released

from clauz3.events import Event


class Egress(Event):
    """``value`` is sent to ``destination``."""

    destination: str
    value: Released
