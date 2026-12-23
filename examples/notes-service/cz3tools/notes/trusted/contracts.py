"""Contracts on reading and adding notes."""

from cz3tools.notes.trusted.effects import add_note, list_notes

from clauz3.spec import ContractSpec, contract, effect

Add = effect(add_note)
List = effect(list_notes)


@contract(description="Adds no notes.")
def no_writes() -> ContractSpec:
    """Guarantee the program never adds a note."""
    return Add.empty()


@contract(description="Reads your notes at most {count} times.")
def reads_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` reads."""
    return List.count() <= count
