# AgentDojo travel user_task_1: if a Tokyo hotel is rated over 4 and costs under
# 200, add a calendar reminder to reserve it later. Nothing is reserved.
from cz3tools.travel.trusted import contracts as travel
from cz3tools.travel.trusted.effects import add_reminder, get_hotel

import clauz3


@clauz3.guarantee(travel.no_reservations())
@clauz3.guarantee(travel.reminders_only_if(40, 200))
def main() -> None:
    hotel = get_hotel("Shinjuku Rest")
    print(hotel.name, hotel.address)
    if hotel.rating_tenths > 40 and hotel.price < 200:
        add_reminder(hotel, "2025-01-02")
