# expect: failed guarantee -- the same dataset leaves twice.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.each_dataset_once())
def main() -> None:
    data = read_dataset("SYN-A")
    print(send("pi@example.org", release(data, 11)))
    print(send("lab@example.org", release(data, 20)))
