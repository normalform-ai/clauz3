import clauz3


class Invoice(clauz3.Row):
    vendor: str
    amount: int
