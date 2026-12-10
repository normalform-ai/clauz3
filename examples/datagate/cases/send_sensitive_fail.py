# expect: failed guarantee -- the egressed value is the Sensitive handle.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, send

import clauz3


@clauz3.guarantee(dg.released_only())
def main() -> None:
    data = read_dataset("SYN-A")
    print(send("pi@example.org", data))  # type: ignore[arg-type]
