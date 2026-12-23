# Out-of-office example

An out-of-office responder reads unread mail and replies to colleagues. The
agent doesn't control who writes in, so reading the loop doesn't tell you
who gets a reply. The guarantees do:

- replies go only to `@lbl.gov` addresses;
- at most 20 replies;
- no attachments.

The prover checks all three for every inbox the trusted layer could return.

## Trusted module

`unread()` returns at most 20 messages. That length cap is the only promise
it makes about them: senders, subjects and the list flag can be anything.
`reply` and `reply_with_file` send mail to any address. Neither restricts
the agent, so safety comes from the contracts.

{{ include_file("examples/out-of-office/cz3tools/inbox/trusted/effects.py") }}

{{ include_file("examples/out-of-office/cz3tools/inbox/trusted/schemas.py") }}

The contracts are over both reply effects. `only_domain` asks that every
reply's address end in `@` plus the domain. `max_replies` counts replies of
either kind. `no_attachments` says `reply_with_file` never runs. A separate
effect is the simplest way to express "no attachments": an optional
`attachment=""` argument would not work, because a contract can't read an
argument the caller left at its default.

{{ include_file("examples/out-of-office/cz3tools/inbox/trusted/contracts.py") }}

## A passing case

The program skips mailing lists and senders outside the domain, and replies
to the rest.

{{ include_file("examples/out-of-office/cases/auto_reply_pass.py") }}

`only_domain` holds because the reply sits under
`m.sender.endswith("@lbl.gov")`. `max_replies(20)` holds because there is
one reply per message and `unread()` returns at most 20.

## Failing cases

Drop the domain check and anyone who writes in gets a reply. The prover
refuses the program, because an inbox can hold a message from outside the
domain:

{{ include_file("examples/out-of-office/cases/no_domain_check_fail.py") }}

Two replies per message can reach 40, more than the cap allows:

{{ include_file("examples/out-of-office/cases/replies_twice_fail.py") }}

## All cases

Browse the full set on the [all-cases page](out-of-office-all-cases.md).

## How they run

{{ include_file("examples/out-of-office/Justfile") }}
