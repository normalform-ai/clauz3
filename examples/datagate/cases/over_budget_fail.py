# expect: failed guarantee -- thresholds 11 + 20 exceed the budget of 30.
from cz3tools.datagate.trusted import contracts as dg
from cz3tools.datagate.trusted.effects import read_dataset, release, send

import clauz3


@clauz3.guarantee(dg.threshold_budget(30))
def main() -> None:
    print(send("pi@example.org", release(read_dataset("SYN-A"), 11)))
    print(send("pi@example.org", release(read_dataset("SYN-B"), 20)))
