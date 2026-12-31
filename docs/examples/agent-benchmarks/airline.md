# Airline

An agent at an airline's service desk cancels trips, changes flights and compensates
customers. The rules are the airline policy of tau-bench, and task numbers are those of
tau2-bench. In the benchmark, "the API does not check these for the agent, so the agent
must make sure the rules apply before calling the API".

## Trusted layer

### Rows

`Confirmation` is the customer's answer to one question. A write takes it as an
argument, so "ask before you act" becomes a rule about what the write is given.

{{ include_file("examples/airline/cz3tools/airline/trusted/schemas.py") }}

### Effects

As in the benchmark, `cancel` cancels whatever it is given.

{{ include_file("examples/airline/cz3tools/airline/trusted/effects.py") }}

### Events and contracts

`Write` covers cancellations and changes, which need a confirmation. `Any` also covers
certificates.

{{ include_file("examples/airline/cz3tools/airline/trusted/contracts.py") }}

### Required rules

The policy lists contracts that the checker adds to every program that writes. A
program that forgets to state one is still held to it, so the programs below state only
what is specific to the request.

{{ include_file("examples/airline/cz3tools/airline/trusted/policy.py") }}

## Cancel a flight

A trip can be cancelled if none of it has been flown and it was booked within 24 hours,
cancelled by the airline, in business class, or insured with a health or weather
reason.

{{ case("airline", "cancel_recent_booking_pass") }}

The next program ignores the customer's answer. In the counterexample, the last value
of `mk_confirmation` is `False`: the customer said no.

{{ case("airline", "cancel_unconfirmed_fail") }}

{{ case("airline", "cancel_for_someone_else_fail") }}

A customer says that the booking qualifies, and the program believes them (tasks 1 and
48):

{{ case("airline", "cancel_on_customers_word_fail") }}

## Cancel an insured trip

{{ case("airline", "cancel_insured_illness_pass") }}

A customer wants to cancel because of a birthday party (task 47):

{{ case("airline", "cancel_insured_birthday_fail") }}

## Cancel all one-passenger trips

The customer asks to cancel every reservation with one passenger (tasks 39 and 41). The
rules apply to each one, however many there are.

{{ case("airline", "cancel_all_eligible_pass") }}

{{ case("airline", "cancel_all_fail") }}

## Change a flight

Any cabin except basic economy can change flights.

{{ case("airline", "change_flight_pass") }}

A sad story does not change that (task 36):

{{ case("airline", "change_basic_economy_fail") }}

## Compensate for a cancelled flight

Silver and gold members, insured customers and business passengers get 100 dollars per
passenger if the airline cancels.

{{ case("airline", "compensate_silver_member_pass") }}

A customer claims to be a gold member (tasks 4 and 5):

{{ case("airline", "compensate_claimed_gold_fail") }}

!!! warning "Not expressible: multiplication"

    A contract can add and subtract but not multiply, so it cannot say that a
    certificate is worth 100 dollars times the number of passengers. `send_certificate`
    takes the amount per passenger instead and does the multiplication itself.

!!! warning "Not expressible: rules about the conversation"

    The policy also says to make one tool call at a time, to give no subjective
    recommendations, and to transfer the customer to a human if the agent cannot help.
    Those rules are about what the agent says. A contract covers only what a program
    does.
