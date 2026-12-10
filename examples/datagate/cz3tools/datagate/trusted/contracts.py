"""Contracts for the data gate, stated over the fields of the egressed row."""

from cz3tools.datagate.trusted.events import Egress

from clauz3.spec import ContractSpec, contract


@contract(description="Only released data leaves the program.")
def released_only() -> ContractSpec:
    """Guarantee every egressed value is a ``Released`` row from ``release``."""
    return Egress.all(lambda e: e.value.kind == "released")


@contract(description="Every egressed table has minimum cell size {k} or more.")
def min_cell_size(k: int) -> ContractSpec:
    """Guarantee every egressed value was released at threshold ``k`` or more."""
    return Egress.all(lambda e: e.value.k >= k)


@contract(description="Only datasets {ids} leave the program.")
def only_datasets(ids: list[str]) -> ContractSpec:
    """Guarantee every egressed value was released from one of ``ids``."""
    return Egress.all(lambda e: e.value.dataset in ids)


@contract(description="Each dataset leaves the program at most once.")
def each_dataset_once() -> ContractSpec:
    """Guarantee no two egressed values come from the same dataset."""
    return Egress.distinct(lambda e: e.value.dataset)


@contract(description="At most {n} released tables of dataset {dataset} leave.")
def egress_of_at_most(dataset: str, n: int) -> ContractSpec:
    """Cap the egress of one dataset's releases."""
    return Egress.where(lambda e: e.value.dataset == dataset).count() <= n


@contract(
    description="The cell-size thresholds of all egressed tables sum to at most {n}."
)
def threshold_budget(n: int) -> ContractSpec:
    """Bound ``sum(e.value.k)`` over every egress (a toy budget, for ``sum``)."""
    return Egress.sum(lambda e: e.value.k) <= n


@contract(description="No released table of dataset {dataset} leaves.")
def never_egress(dataset: str) -> ContractSpec:
    """Forbid egress of one dataset's releases."""
    return Egress.where(lambda e: e.value.dataset == dataset).empty()
