# Release and send every dataset once, in a loop over a trusted list.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import datasets, read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.released_only())
@clauz3.guarantee(dg.min_cell_size(11))
def main() -> None:
    for entry in datasets():
        print(send("pi@example.org", release(read_dataset(entry.id), 11)))
