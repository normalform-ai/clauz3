# expect: failed guarantee -- SYN-C's release leaves.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.never_egress("SYN-C"))
def main() -> None:
    print(send("pi@example.org", release(read_dataset("SYN-C"), 11)))
