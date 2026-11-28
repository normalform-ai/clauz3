# ruff: noqa: F821
from tools.lims.trusted import contracts as lims
from tools.lims.trusted.effects import order_oligo

import clauz3


# One clean order and one that contains the motif: the guarantee is refuted.
@clauz3.guarantee(lims.no_hazard_sequence_any_case("GATTACAGATTACA"))
def main() -> None:
    order_oligo("ATGGCTAGCTTGACCTAGGA", 200)
    order_oligo("ATGCCGTAGATTACAGATTACATTGGC", 500)
