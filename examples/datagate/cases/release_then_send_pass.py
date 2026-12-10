# Read, release at k=11, send: only released data leaves, at k >= 11.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.released_only())
@clauz3.guarantee(dg.min_cell_size(11))
@clauz3.guarantee(dg.only_datasets(["SYN-A"]))
def main() -> None:
    data = read_dataset("SYN-A")
    table = release(data, 11)
    print(table.table)
    print(send("pi@example.org", table))
