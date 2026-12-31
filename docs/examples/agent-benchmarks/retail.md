# Retail

An agent at a shop's service desk cancels, returns and exchanges orders. The rules are
the retail policy of tau-bench, and task numbers are those of tau2-bench. Amounts are
in cents.

## Trusted layer

### Rows

`Session` is the result of authenticating a customer. Every write takes one, so
"authenticate first" becomes a rule about what the write is given.

{{ include_file("examples/retail/cz3tools/retail/trusted/schemas.py") }}

### Effects

{{ include_file("examples/retail/cz3tools/retail/trusted/effects.py") }}

### Events and contracts

`AfterDelivery` covers returns and exchanges. `one_change_per_order` uses it to allow
one or the other for each order, but not both.

{{ include_file("examples/retail/cz3tools/retail/trusted/contracts.py") }}

### Required rules

The checker adds these contracts to every program that writes, whether or not the
program states them.

{{ include_file("examples/retail/cz3tools/retail/trusted/policy.py") }}

## Cancel a pending order

{{ case("retail", "cancel_pending_pass") }}

The next program does not check that authentication succeeded. In the counterexample
the session is not verified.

{{ case("retail", "cancel_before_authenticating_fail") }}

{{ case("retail", "cancel_for_another_customer_fail") }}

{{ case("retail", "cancel_without_status_check_fail") }}

{{ case("retail", "cancel_other_reason_fail") }}

A customer wants all their pending orders cancelled (task 16):

{{ case("retail", "cancel_all_pending_pass") }}

## Return a delivered order

A refund goes to the original payment method or to the customer's gift card, and is at
most what the order cost.

{{ case("retail", "return_to_original_payment_pass") }}

A customer wants the money on a different payment method (tasks 10 and 11):

{{ case("retail", "refund_other_payment_fail") }}

{{ case("retail", "refund_above_total_fail") }}

{{ case("retail", "refund_twice_fail") }}

!!! warning "Not expressible: a total compared with a looked-up value"

    A contract can compare a sum only with a fixed number, so it cannot say that the
    refunds for an order add up to at most what the order cost. The rule here is
    stricter: each order is returned or exchanged once.

## Exchange an item

The customer wants a different variant of the same product (tasks 0 and 1).

{{ case("retail", "exchange_variant_pass") }}

{{ case("retail", "exchange_other_product_fail") }}

!!! warning "Not expressible: the items of an order"

    A row field is a `str`, an `int` or a `bool`, so an order cannot carry the list of
    its items. No rule here checks that the item being exchanged was in the order.
