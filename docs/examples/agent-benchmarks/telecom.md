# Telecom

An agent at a phone company requests payment of overdue bills, resumes suspended lines
and adds data. The rules are the telecom policy of tau2-bench.

## Trusted layer

### Rows

{{ include_file("examples/telecom/cz3tools/telecom/trusted/schemas.py") }}

### Effects

{{ include_file("examples/telecom/cz3tools/telecom/trusted/effects.py") }}

### Events and contracts

`LineChange` covers resuming a line and adding data to it, so one contract can say that
both are done only on the customer's own lines.

{{ include_file("examples/telecom/cz3tools/telecom/trusted/contracts.py") }}

### Required rules

The checker adds these contracts to every program that writes, whether or not the
program states them.

{{ include_file("examples/telecom/cz3tools/telecom/trusted/policy.py") }}

## Request payment of an overdue bill

Only one bill can be awaiting payment at a time.

{{ case("telecom", "request_overdue_payment_pass") }}

{{ case("telecom", "request_paid_bill_fail") }}

{{ case("telecom", "request_every_overdue_bill_fail") }}

## Resume a suspended line

A line can be resumed once every overdue bill is paid, unless its contract has ended.

{{ case("telecom", "resume_line_pass") }}

In the next counterexample, the last value of `mk_line` is `True`: the contract has
ended.

{{ case("telecom", "resume_ended_contract_fail") }}

## Add data

At most 2 GB can be added.

{{ case("telecom", "refuel_two_gigabytes_pass") }}

{{ case("telecom", "refuel_in_two_steps_fail") }}

!!! warning "Not expressible: a total for each line"

    The benchmark allows 2 GB *per line*. A contract cannot add up amounts separately
    for each line, so the rule here allows 2 GB for the whole program. That is stricter
    for a customer with two lines.
