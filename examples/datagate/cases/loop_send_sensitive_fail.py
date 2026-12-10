# expect: failed guarantee -- inside the loop the handle itself is sent.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import datasets, read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.released_only())
def main() -> None:
    for entry in datasets():
        data = read_dataset(entry.id)
        print(send("lab@example.org", release(data, 11)))
        print(send("pi@example.org", data))  # type: ignore[arg-type]
