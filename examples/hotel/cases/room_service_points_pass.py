# SOPBench hotel, place_room_service_order: a checked-in guest pays with loyalty
# points, within hours and under the limit of 3 orders a day.
from cz3tools.hotel.trusted import contracts as hotel
from cz3tools.hotel.trusted.effects import get_stay, order_with_points, price_tray

import clauz3


@clauz3.guarantee(hotel.only_guest("Noor Haddad"))
@clauz3.guarantee(hotel.room_service_rules(3))
@clauz3.guarantee(hotel.one_order_per_guest())
def main() -> None:
    stay = get_stay("Noor Haddad")
    tray = price_tray("cheesecake,coffee")
    if (
        stay.checked_in
        and tray.kitchen_open
        and stay.orders_today < 3
        and stay.points >= tray.points
    ):
        order_with_points(stay, tray)
