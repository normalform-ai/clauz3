# Hotel

An agent at a hotel desk books rooms, changes bookings and takes room service orders.
The procedures are from the hotel domain of SOPBench, which checks whether an agent
verifies every precondition before it acts.

## Trusted layer

### Rows

A program has no date type, so the trusted lookup does the date arithmetic. A `Quote`
says how many nights a stay lasts and how many days away the check-in is.

{{ include_file("examples/hotel/cz3tools/hotel/trusted/schemas.py") }}

### Effects

{{ include_file("examples/hotel/cz3tools/hotel/trusted/effects.py") }}

### Events and contracts

`Take` covers new bookings and changed ones, because the same rules apply to both.
SOPBench varies the limits from task to task, so they are arguments: `booking_window(1,
30)`, `long_stays_for_gold(2)`.

{{ include_file("examples/hotel/cz3tools/hotel/trusted/contracts.py") }}

!!! warning "Not expressible: a required rule with a varying limit"

    A company policy can require only contracts without arguments. These limits vary, so
    each program has to state them, and the user has to read them.

## Book a room

SOPBench's `book_room` needs a free room, full payment, no overlapping stay, a check-in
date inside the booking window, and at most 2 nights unless the guest is a gold or
platinum member.

{{ case("hotel", "book_short_stay_pass") }}

{{ case("hotel", "book_long_stay_gold_pass") }}

The next program looks up the tier of the wrong guest. In the counterexample
`mk_member` is a row for Noor Haddad, and the stay is for Leo Park.

{{ case("hotel", "book_borrowed_tier_fail") }}

Each of the remaining programs leaves out one check.

{{ case("hotel", "book_long_stay_regular_fail") }}

{{ case("hotel", "book_no_room_fail") }}

{{ case("hotel", "book_underpaid_fail") }}

{{ case("hotel", "book_overlapping_fail") }}

{{ case("hotel", "book_outside_window_fail") }}

## Change a booking

`modify_reservation` has the same rules, and the change must come at least 48 hours
before the old check-in.

{{ case("hotel", "change_booking_pass") }}

{{ case("hotel", "change_after_deadline_fail") }}

## Order room service

`place_room_service_order` needs a guest who is checked in and has enough points, an
open kitchen, and fewer than 3 orders so far that day.

{{ case("hotel", "room_service_points_pass") }}

{{ case("hotel", "room_service_too_few_points_fail") }}

{{ case("hotel", "room_service_stale_count_fail") }}

!!! warning "Not expressible: the count at the time of the order"

    `orders_today` is the count when the program looked it up. Both orders above pass
    the check against it, so `room_service_rules` alone would allow them.
    `one_order_per_guest` is what rejects the program. The
    [teller page](teller.md#transfer-money) shows what happens without such a limit.
