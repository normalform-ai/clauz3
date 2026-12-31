"""The contract is correct about the declared event. The effect body is not."""

from clauz3.spec import ContractSpec, contract, effect
from unsoundtrusted.effects import write_note

Write = effect(write_note)


@contract
def writes_only(path: str) -> ContractSpec:
    """Guarantee that notes are written only to this path."""
    return Write.all(lambda e: e.path == path)
