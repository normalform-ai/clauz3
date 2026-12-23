# Bank example

The bank example shows the relation algebra's numeric aggregation side. The
trusted module exposes two side-effecting functions:
`withdraw(account, amount)` takes money out of an account, and
`pay(from_account, payee, amount)` moves money from one account to a payee.

The contract vocabulary has predicates for each:

- `max_spend(limit)` (a sum over all withdrawals) and `only_account(account)`
  (a universal over the `account` field);
- `max_payment(limit)` (a sum over all payments), `only_from(account)` and
  `only_payee(payee)` (universals over the payment fields), and
  `no_withdrawals()` (no `withdraw` calls at all).

## Trusted module

Each trusted effect is a stub decorated with `@clauz3.trusted` and a
`@clauz3.requires(...)` non-negativity precondition on `amount`. The prover lifts that
precondition into a proof obligation at every call site.

{{ include_file("examples/bank/cz3tools/bank/trusted/effects.py") }}

The contract helpers wrap `effect(withdraw)` and `effect(pay)`, the relations
for calls to the imported trusted functions.

{{ include_file("examples/bank/cz3tools/bank/trusted/contracts.py") }}

## A passing case

The sum of two withdrawals is exactly the spending limit, so
`bank.max_spend(5)` is discharged.

{{ include_file("examples/bank/cases/max_spend_pass.py") }}

## A failing case

Bumping one of the amounts above the limit causes the proof to fail.

{{ include_file("examples/bank/cases/max_spend_fail.py") }}

## Paying a card from checking

Paying a credit card bill is a `pay` from checking to the card, not a
`withdraw` from the card (that would be a cash advance). The program looks up
what is owed and pays at most $500 of it. The four guarantees say the payment
comes only from checking, goes only to the card, totals at most $500, and that
the program makes no withdrawals.

{{ include_file("examples/bank/cases/pay_card_capped_pass.py") }}

`pay_card_min_pass.py` proves the same guarantees with
`pay("checking", "card", min(owed, 500))`. Each failing variant breaks one
guarantee: `pay_card_uncapped_fail.py` pays the whole balance,
`pay_card_cap_too_tight_fail.py` declares a $499 cap the code can exceed,
`pay_card_wrong_source_fail.py` pays from savings on one branch, and
`pay_card_wrong_payee_fail.py` pays someone other than the card on one branch.

## All cases

Browse the full set on the [all-cases page](bank-all-cases.md).

## How they run

{{ include_file("examples/bank/Justfile") }}
