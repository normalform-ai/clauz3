"""The airline's rules, stated over the rows a write is given."""

from cz3tools.airline.trusted.effects import cancel, change_flight, send_certificate

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Cancel = effect(cancel)
Change = effect(change_flight)
Certificate = effect(send_certificate)
Write = effect(cancel, change_flight)
Any = effect(cancel, change_flight, send_certificate)


@contract(description="Only the customer's own reservations are touched.")
def own_reservations() -> ContractSpec:
    """Guarantee every write is on a reservation of the user it names."""
    return Any.all(lambda w: w.reservation.user_id == w.user.user_id)


@contract(description="The customer confirmed each cancellation and change.")
def confirmed() -> ContractSpec:
    """Guarantee each write has a yes for that action on that reservation."""
    return ConjunctionSpec(
        (
            Cancel.all(lambda c: c.confirmation.action == "cancel"),
            Change.all(lambda c: c.confirmation.action == "change"),
            Write.all(
                lambda w: (
                    w.confirmation.yes
                    and w.confirmation.target == w.reservation.reservation_id
                )
            ),
        )
    )


@contract(description="Cancellations follow the airline's cancellation rules.")
def cancellation_rules() -> ContractSpec:
    """Guarantee no flown trip is cancelled, and each cancelled one was booked
    within 24 hours, cancelled by the airline, in business, or insured with a
    health or weather reason."""
    return Cancel.all(
        lambda c: (
            not c.reservation.partly_flown
            and (
                c.reservation.hours_since_booking <= 24
                or c.reservation.cancelled_by_airline
                or c.reservation.cabin == "business"
                or (c.reservation.insured and c.reason in ["health", "weather"])
            )
        )
    )


@contract(description="Basic economy flights are never changed.")
def no_basic_economy_changes() -> ContractSpec:
    """Guarantee no basic economy reservation changes flights."""
    return Change.all(lambda c: c.reservation.cabin != "basic_economy")


@contract(description="Certificates follow the airline's compensation rules.")
def compensation_rules() -> ContractSpec:
    """Guarantee each certificate is for a flight the airline cancelled, goes to
    an eligible customer, and is worth 100 dollars per passenger."""
    return Certificate.all(
        lambda c: (
            c.reservation.cancelled_by_airline
            and (
                c.user.membership in ["silver", "gold"]
                or c.reservation.insured
                or c.reservation.cabin == "business"
            )
            and c.dollars_per_passenger == 100
        )
    )


@contract(description="At most {count} reservations are cancelled.")
def cancellations_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` cancellations."""
    return Cancel.count() <= count


@contract(description="Only reservations {ids} are changed or cancelled.")
def only_reservations(ids: list[str]) -> ContractSpec:
    """Guarantee every write is on one of the named reservations."""
    return Any.all(lambda w: w.reservation.reservation_id in ids)
