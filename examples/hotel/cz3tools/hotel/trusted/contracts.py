"""The hotel's rules. The limits SOPBench varies per task are arguments."""

from cz3tools.hotel.trusted.effects import (
    book_room,
    change_booking,
    order_with_points,
)

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Book = effect(book_room)
Change = effect(change_booking)
Take = effect(book_room, change_booking)
Order = effect(order_with_points)


@contract(description="Only {guest}'s bookings and room service are touched.")
def only_guest(guest: str) -> ContractSpec:
    """Guarantee every booking, change and room service order is for ``guest``."""
    return ConjunctionSpec(
        (
            Take.all(lambda b: b.quote.guest == guest),
            Order.all(lambda o: o.stay.guest == guest),
        )
    )


@contract(description="At most {count} bookings are made or changed.")
def bookings_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` bookings and changes together."""
    return Take.count() <= count


@contract(description="A room of the type is free for every night.")
def room_available() -> ContractSpec:
    """Guarantee every booking or change is to a room type with a free room."""
    return Take.all(lambda b: b.quote.rooms_free >= 1)


@contract(description="The payment covers the cost.")
def paid_in_full() -> ContractSpec:
    """Guarantee every payment is at least the quoted cost."""
    return Take.all(lambda b: b.payment >= b.quote.cost)


@contract(description="The payment is at most {dollars}.")
def payment_at_most(dollars: int) -> ContractSpec:
    """Guarantee payments in this run come to at most ``dollars``."""
    return Take.sum(lambda b: b.payment) <= dollars


@contract(description="The guest has no other booking in that period.")
def no_overlapping_stay() -> ContractSpec:
    """Guarantee no booking overlaps another one of the same guest."""
    return Take.all(lambda b: not b.quote.overlapping)


@contract(description="Check-in is {earliest} to {latest} days from now.")
def booking_window(earliest: int, latest: int) -> ContractSpec:
    """Guarantee every check-in is within the booking window."""
    return Take.all(
        lambda b: b.quote.lead_days >= earliest and b.quote.lead_days <= latest
    )


@contract(description="Stays over {nights} nights are only for gold or platinum.")
def long_stays_for_gold(nights: int) -> ContractSpec:
    """Guarantee each stay is at most ``nights`` nights, or the guest being
    booked is a gold or platinum member."""
    return Take.all(
        lambda b: (
            b.quote.nights <= nights
            or (
                b.member.guest == b.quote.guest
                and b.member.tier in ["gold", "platinum"]
            )
        )
    )


@contract(description="Bookings change at least {hours} hours before check-in.")
def changes_before(hours: int) -> ContractSpec:
    """Guarantee each changed booking is confirmed, belongs to the guest, and
    is at least ``hours`` hours from check-in."""
    return Change.all(
        lambda c: (
            c.booking.status == "confirmed"
            and c.booking.guest == c.quote.guest
            and c.booking.hours_to_check_in >= hours
        )
    )


@contract(description="Room service rules hold; at most {orders_per_day} orders a day.")
def room_service_rules(orders_per_day: int) -> ContractSpec:
    """Guarantee each order is for a checked-in guest with enough points, while
    the kitchen is open, with fewer than ``orders_per_day`` orders before it.

    ``orders_today`` is as of the lookup, so this alone does not see orders the
    same run already made; pair it with ``one_order_per_guest``.
    """
    return Order.all(
        lambda o: (
            o.stay.checked_in
            and o.stay.points >= o.tray.points
            and o.tray.kitchen_open
            and o.stay.orders_today < orders_per_day
        )
    )


@contract(description="Each guest gets at most one room service order.")
def one_order_per_guest() -> ContractSpec:
    """Guarantee no guest has two room service orders in this run."""
    return Order.distinct(lambda o: o.stay.guest)
