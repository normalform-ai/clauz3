# Two datasets, once each, within a threshold budget and a per-dataset cap.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.each_dataset_once())
@clauz3.guarantee(dg.egress_of_at_most("SYN-A", 1))
@clauz3.guarantee(dg.threshold_budget(30))
@clauz3.guarantee(dg.never_egress("SYN-C"))
def main() -> None:
    print(send("pi@example.org", release(read_dataset("SYN-A"), 11)))
    print(send("pi@example.org", release(read_dataset("SYN-B"), 11)))
