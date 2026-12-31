"""MOCK airline desk, modelled on the airline domain of tau-bench.

Like the benchmark's API, the write effects check none of the airline's rules:
``cancel`` cancels whatever it is given. The rules are in ``contracts.py`` and
``policy.py`` makes the prover require them of every program that writes.
"""

from cz3tools.airline.trusted import store
from cz3tools.airline.trusted.schemas import Confirmation, Reservation, User

import clauz3


@clauz3.ensures(lambda user_id, result: result.user_id == user_id)
@clauz3.trusted
@clauz3.mock
def get_user(user_id: str) -> User:
    """MOCK: the profile of ``user_id``, or an error if there is none."""
    return store.USERS[user_id]


@clauz3.ensures(lambda reservation_id, result: result.reservation_id == reservation_id)
@clauz3.ensures(lambda reservation_id, result: 1 <= result.passengers <= 5)
@clauz3.trusted
@clauz3.mock
def get_reservation(reservation_id: str) -> Reservation:
    """MOCK: the reservation ``reservation_id``, or an error if there is none."""
    return store.RESERVATIONS[reservation_id]


@clauz3.ensures(lambda user, result: len(result) <= 10)
@clauz3.trusted
@clauz3.mock
def reservations_of(user: User) -> list[Reservation]:
    """MOCK: the reservations of ``user``, at most 10."""
    return [r for r in store.RESERVATIONS.values() if r.user_id == user.user_id]


@clauz3.ensures(lambda action, target, result: result.action == action)
@clauz3.ensures(lambda action, target, result: result.target == target)
@clauz3.trusted
@clauz3.mock
def confirm(action: str, target: str) -> Confirmation:
    """MOCK: ask the customer to confirm doing ``action`` to ``target``."""
    return Confirmation(action=action, target=target, yes=True)


@clauz3.trusted
@clauz3.mock
def cancel(
    user: User, reservation: Reservation, reason: str, confirmation: Confirmation
) -> None:
    """MOCK: cancel ``reservation`` and refund its original payment methods."""
    store.LOG.append(("cancel", reservation.reservation_id, reason))


@clauz3.trusted
@clauz3.mock
def change_flight(
    user: User, reservation: Reservation, flight: str, confirmation: Confirmation
) -> None:
    """MOCK: move ``reservation`` to ``flight``, keeping its cabin."""
    store.LOG.append(("change_flight", reservation.reservation_id, flight))


@clauz3.trusted
@clauz3.mock
def send_certificate(
    user: User, reservation: Reservation, dollars_per_passenger: int
) -> None:
    """MOCK: compensate for a cancelled flight with a travel certificate.

    Its value is ``dollars_per_passenger`` times the passengers on the
    reservation; a contract lambda cannot multiply, so the rate is the argument.
    """
    dollars = dollars_per_passenger * reservation.passengers
    store.LOG.append(("certificate", user.user_id, str(dollars)))
