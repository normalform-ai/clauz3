# expect: failed guarantee -- a table released at k=5 under min_cell_size(11).
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.min_cell_size(11))
def main() -> None:
    print(send("pi@example.org", release(read_dataset("SYN-A"), 5)))
