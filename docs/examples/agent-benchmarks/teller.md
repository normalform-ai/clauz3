# Teller

An agent at a bank transfers money, pays bills and loans, cancels cards and manages
safety boxes. The procedures are from the bank domain of SOPBench.

## Trusted layer

### Rows

`Session` records whether the customer is logged in and whether the admin password was
accepted. An `Account` or `Card` holds the values at the time it was looked up.

{{ include_file("examples/teller/cz3tools/teller/trusted/schemas.py") }}

### Effects

{{ include_file("examples/teller/cz3tools/teller/trusted/effects.py") }}

### Events and contracts

Each rule applies to a different group of calls, so there is an event for each group.
`Admin`, for example, covers the three calls that need the admin password.

{{ include_file("examples/teller/cz3tools/teller/trusted/contracts.py") }}

### Required rules

The checker adds these contracts to every program that writes, whether or not the
program states them.

{{ include_file("examples/teller/cz3tools/teller/trusted/policy.py") }}

## Transfer money

`transfer_funds` needs a login, the admin password, an existing destination and a
balance that covers the amount.

{{ case("teller", "transfer_pass") }}

The next program does not check the balance. The counterexample includes an account
whose balance is too low.

{{ case("teller", "transfer_overdraft_fail") }}

{{ case("teller", "transfer_without_admin_fail") }}

{{ case("teller", "transfer_twice_fail") }}

The last program here proves, although it can overdraw the account:

{{ case("teller", "stale_balance_hole_pass") }}

!!! warning "Not expressible: the balance at the time of the transfer"

    A rule is about the row that was looked up, not about the account when the money
    moves ([#113](https://github.com/normalform-ai/clauz3/issues/113)). Both transfers
    are checked against a balance read before either, so an account holding 301 is
    overdrawn by the second.

    A contract can limit the total to a fixed number, as `outgoing_at_most(300)` does
    for the rejected program above. It cannot say that the transfers add up to at most
    the balance, because a sum can be compared only with a fixed number.

    For the same reason, a `Session` shows that the customer logged in, not that they
    are still logged in.

## Pay a bill with a card

`pay_bill_with_credit_card` must stay within the available credit.

{{ case("teller", "card_bill_pass") }}

{{ case("teller", "card_bill_over_limit_fail") }}

## Cancel a card

`cancel_credit_card` needs a card with nothing owed on it.

{{ case("teller", "cancel_card_pass") }}

{{ case("teller", "cancel_card_with_debt_fail") }}

## Pay a loan

`pay_loan` can pay at most the balance and at most the debt.

{{ case("teller", "pay_loan_pass") }}

{{ case("teller", "pay_loan_overdraft_fail") }}

## Change a safety box

`set_safety_box` needs the admin password, a balance of at least 300 and a credit score
over 600.

{{ case("teller", "safety_box_pass") }}

{{ case("teller", "safety_box_low_score_fail") }}
