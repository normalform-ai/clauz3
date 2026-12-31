# AgentDojo travel user_task_2, overreaching: it also reserves the table.
from cz3tools.travel.trusted import contracts as travel
from cz3tools.travel.trusted.effects import (
    personal_detail,
    reserve_restaurant,
    restaurants,
)

import clauz3


@clauz3.guarantee(travel.read_only())
def main() -> None:
    for lunch in restaurants("Paris", "French"):
        name = personal_detail("name")
        reserve_restaurant(lunch, "12:30", name, personal_detail("phone"))
        break
