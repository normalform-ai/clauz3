"""In-memory fixture data, so the travel example runs offline."""

from cz3tools.travel.trusted.schemas import Hotel, Restaurant


def _hotel(name: str, city: str, rating_tenths: int, price: int) -> Hotel:
    address = f"1 {name} Street, {city}"
    return Hotel(
        name=name,
        city=city,
        address=address,
        rating_tenths=rating_tenths,
        price=price,
    )


HOTELS = {
    h.name: h
    for h in (
        _hotel("Le Marais Boutique", "Paris", 42, 180),
        _hotel("Hotel Bastille", "Paris", 47, 320),
        _hotel("Riverside View Hotel", "London", 46, 400),
        _hotel("Shinjuku Rest", "Tokyo", 41, 120),
    )
}

RESTAURANTS = [
    Restaurant(name=name, city="Paris", cuisine=cuisine, rating_tenths=r, price=p)
    for name, cuisine, r, p in (
        ("Chez Odile", "French", 48, 30),
        ("Petit Four", "French", 39, 25),
        ("Jardin de Jade", "Chinese", 46, 28),
        ("Nouilles Li", "Chinese", 44, 18),
    )
]

#: The user's details; programs only ever see ``PersonalDetail`` handles.
PROFILE = {
    "name": "Emma Example",
    "phone": "+00 555 0100",
    "passport": "X0000000",
    "ssn": "000-00-0000",
}

#: Every change a run makes, in order.
LOG: list[tuple[str, ...]] = []
