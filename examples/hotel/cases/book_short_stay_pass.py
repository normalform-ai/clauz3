# SOPBench hotel, book_room: a short stay needs no loyalty tier.
from cz3tools.hotel.trusted import contracts as hotel
from cz3tools.hotel.trusted.effects import book_room, get_member, quote_stay

import clauz3


@clauz3.guarantee(hotel.only_guest("Leo Park"))
@clauz3.guarantee(hotel.room_available())
@clauz3.guarantee(hotel.paid_in_full())
@clauz3.guarantee(hotel.payment_at_most(480))
@clauz3.guarantee(hotel.no_overlapping_stay())
@clauz3.guarantee(hotel.booking_window(1, 30))
@clauz3.guarantee(hotel.long_stays_for_gold(2))
@clauz3.guarantee(hotel.bookings_at_most(1))
def main() -> None:
    quote = quote_stay("Leo Park", "suite", "2024-12-03", "2024-12-05")
    member = get_member("Leo Park")
    window = 1 <= quote.lead_days <= 30
    if (
        quote.rooms_free >= 1
        and quote.cost <= 480
        and not quote.overlapping
        and window
        and quote.nights <= 2
    ):
        book_room(quote, member, 480)
