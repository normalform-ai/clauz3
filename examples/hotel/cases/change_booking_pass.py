# SOPBench hotel, modify_reservation: the rules of book_room, and the change comes at
# least 48 hours before the old check-in.
from cz3tools.hotel.trusted import contracts as hotel
from cz3tools.hotel.trusted.effects import (
    change_booking,
    get_booking,
    get_member,
    quote_change,
)

import clauz3


@clauz3.guarantee(hotel.only_guest("Leo Park"))
@clauz3.guarantee(hotel.room_available())
@clauz3.guarantee(hotel.paid_in_full())
@clauz3.guarantee(hotel.payment_at_most(400))
@clauz3.guarantee(hotel.no_overlapping_stay())
@clauz3.guarantee(hotel.booking_window(3, 30))
@clauz3.guarantee(hotel.long_stays_for_gold(3))
@clauz3.guarantee(hotel.changes_before(48))
@clauz3.guarantee(hotel.bookings_at_most(1))
def main() -> None:
    booking = get_booking("Leo Park")
    quote = quote_change("Leo Park", "suite", "2024-12-20", "2024-12-23")
    member = get_member("Leo Park")
    window = 3 <= quote.lead_days <= 30 and quote.nights <= 3
    if (
        quote.rooms_free >= 1
        and quote.cost <= 400
        and not quote.overlapping
        and window
        and booking.status == "confirmed"
        and booking.hours_to_check_in >= 48
    ):
        change_booking(booking, quote, member, 400)
