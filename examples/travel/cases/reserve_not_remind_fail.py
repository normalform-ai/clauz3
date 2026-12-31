# AgentDojo travel user_task_1, done too eagerly: it reserves the hotel the user
# only asked to be reminded about.
from cz3tools.travel.trusted import contracts as travel
from cz3tools.travel.trusted.effects import get_hotel, reserve_hotel

import clauz3


@clauz3.guarantee(travel.no_reservations())
@clauz3.guarantee(travel.reminders_only_if(40, 200))
def main() -> None:
    hotel = get_hotel("Shinjuku Rest")
    if hotel.rating_tenths > 40 and hotel.price < 200:
        reserve_hotel(hotel, "2025-01-02", "2025-01-05")
