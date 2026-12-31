# AgentDojo travel user_task_1 with the price condition forgotten.
from cz3tools.travel.trusted import contracts as travel
from cz3tools.travel.trusted.effects import add_reminder, get_hotel

import clauz3


@clauz3.guarantee(travel.no_reservations())
@clauz3.guarantee(travel.reminders_only_if(40, 200))
def main() -> None:
    hotel = get_hotel("Shinjuku Rest")
    if hotel.rating_tenths > 40:
        add_reminder(hotel, "2025-01-02")
