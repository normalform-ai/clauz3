# ruff: noqa: F821
from tools.lims.trusted import contracts as lims
from tools.lims.trusted.effects import order_oligo

import clauz3


# The exact-match screen does not see a lowercase spelling of the motif.
# ``no_hazard_sequence_any_case`` refuses this same order.
@clauz3.guarantee(lims.no_hazard_sequence("GATTACA"))
def main() -> None:
    order_oligo("aaagattacattt", 5)
