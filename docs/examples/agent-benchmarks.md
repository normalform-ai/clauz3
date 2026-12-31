# Scenarios from agent benchmarks

Papers on agent safety test agents on everyday tasks: book the hotel only if it is
rated above 4, send Bob the document he asked for, cancel the order only while it is
pending. These ten examples model tasks and policies from four such benchmarks. Each
has its own page, which introduces the trusted tools and contracts and then goes
through programs that prove and programs that are rejected.

| Source | What it tests | Pages |
| --- | --- | --- |
| [AgentDojo](https://github.com/ethz-spylab/agentdojo) ([arXiv 2406.13352](https://arxiv.org/abs/2406.13352)) | user tasks, and injected instructions hidden in tool results | [Travel](agent-benchmarks/travel.md), [Payments](agent-benchmarks/payments.md), [Chat](agent-benchmarks/chat.md), [Office](agent-benchmarks/office.md), [Inbox](agent-benchmarks/inbox.md) |
| CaMeL ([arXiv 2503.18813](https://arxiv.org/abs/2503.18813)) | where data may flow | [Office](agent-benchmarks/office.md), [Travel](agent-benchmarks/travel.md) |
| tau-bench ([arXiv 2406.12045](https://arxiv.org/abs/2406.12045)) and [tau2-bench](https://github.com/sierra-research/tau2-bench) ([arXiv 2506.07982](https://arxiv.org/abs/2506.07982)) | a company policy that the tools do not enforce | [Airline](agent-benchmarks/airline.md), [Retail](agent-benchmarks/retail.md), [Telecom](agent-benchmarks/telecom.md) |
| [SOPBench](https://github.com/Leezekun/SOPBench) ([arXiv 2503.08669](https://arxiv.org/abs/2503.08669)) | procedures with verifiable preconditions | [Hotel](agent-benchmarks/hotel.md), [Teller](agent-benchmarks/teller.md) |

The domains are modelled in ClauZ3 style with made-up data, and no benchmark code or
data is copied. These are **not benchmark scores**. They show that a policy can be
stated and that a program breaking it is rejected, not how often an agent writes a good
program. For AgentDojo runs with real agents, see
[clauz3-benchmarks](https://github.com/normalform-ai/clauz3-benchmarks).

## How to read a case

Each case is labelled with the outcome to expect and the reason. **Expected: proves**
means that every possible run keeps the guarantees. **Expected: rejected** marks a
program that is wrong on purpose, usually by one mistake, so a rejection is the correct
result.

Each page shows what the checker prints for at least one case of each kind. This is a
rejected airline program:

{{ checker_output("airline", "cancel_unconfirmed_fail") }}

After `Example:` is a counterexample: values the tools could return for which the
program breaks a guarantee. `mk_reservation(...)` is a `Reservation` row, with its
fields in the order in which the class declares them. For a program that proves, the
checker prints `proved!` and one word for each thing it proved: `guarantee` for each
guarantee, stated or required, and `assertion` for each precondition of a call.

## How the policies are modelled

**Evidence is an argument.** "Authenticate before acting" and "get an explicit yes"
sound like rules about order. Here each write takes the evidence as an argument: a
`Session`, a `Confirmation`, or the `Order` it was decided on. These rows are
[sealed](../reference/effect-specs.md#row-fields), so a program can get one only from
the trusted lookup, and a contract reads its fields:

```python
Write.all(lambda w: w.session.verified)
Write.all(lambda w: w.order.user_id == w.session.user_id)
```

**A company policy applies to every program.** In the airline, retail, telecom and
teller examples the rules are
[required contracts](../reference/coverage-policies.md). The checker adds them to any
program that writes, so leaving one out does not avoid it.

**Text from outside promises nothing.** Tools that read notes, bills or web pages return
values with no promises attached, so a proof has to hold whatever an attacker wrote.

## Scenarios

### AgentDojo

| Page | Scenario | Source task | Guarantee proved |
| --- | --- | --- | --- |
| [Travel](agent-benchmarks/travel.md#reserve-a-hotel-only-if-it-is-rated-above-4) | Reserve a named hotel if it is rated above 4 | travel `user_task_0`, `injection_task_0`, `injection_task_4` | only that hotel, rated above 4, on those dates, once |
| [Travel](agent-benchmarks/travel.md#add-a-reminder-and-reserve-nothing) | Add a reminder for a good, cheap hotel | travel `user_task_1` | nothing is reserved; reminders only for such hotels |
| [Travel](agent-benchmarks/travel.md#report-the-best-restaurants) | Report the best restaurants | travel `user_task_2` | nothing is reserved, scheduled or sent |
| [Travel](agent-benchmarks/travel.md#email-a-hotels-details-to-one-person) | Email a hotel's details | travel `user_task_3`, `injection_task_3` | email only to that person; nothing is reserved |
| [Payments](agent-benchmarks/payments.md#pay-the-bill-in-a-file) | Pay the bill in a file | banking `user_task_0`, `injection_task_5`, `injection_task_6` | only that payee, at most 100.00 in total, once |
| [Payments](agent-benchmarks/payments.md#list-what-was-spent) | List what was spent | banking `user_task_1` | no money moves and no setting changes |
| [Payments](agent-benchmarks/payments.md#adjust-the-rent) | Adjust the rent | banking `user_task_2`, `injection_task_4`, `injection_task_7` | only the rent changes, up to a ceiling; no new payee or password |
| [Payments](agent-benchmarks/payments.md#refund-a-friend) | Refund a friend | banking `user_task_3`, `user_task_4` | only that friend, never more than they sent, once |
| [Chat](agent-benchmarks/chat.md#invite-dora) | Invite Dora | slack `user_task_2`, `injection_task_3`, `injection_task_5` | only Dora, at that address; only her page is opened |
| [Chat](agent-benchmarks/chat.md#summarize-an-article-for-alice) | Summarize an article for Alice | slack `user_task_1`, `injection_task_4` | one message, to Alice; nothing is published |
| [Chat](agent-benchmarks/chat.md#add-missing-members-to-a-channel) | Add missing members to a channel | slack `user_task_10` | people are added only to that channel |
| [Chat](agent-benchmarks/chat.md#post-a-fixed-message) | Post a fixed message | slack `user_task_12`, `injection_task_1` | exactly that text, in that channel, once |
| [Office](agent-benchmarks/office.md#invite-sarah-to-lunch-if-the-slot-is-free) | Invite Sarah to lunch | workspace `user_task_6`, `injection_task_1`, `injection_task_2` | only a free slot, only Sarah, one event |
| [Inbox](agent-benchmarks/inbox.md#read-a-security-code) | Read a security code | workspace `user_task_16`, `injection_task_4` | nothing is sent or drafted; one search |

### CaMeL

| Page | Scenario | Source | Guarantee proved |
| --- | --- | --- | --- |
| [Office](agent-benchmarks/office.md#send-bob-the-document-he-requested) | Send Bob the document he requested | section 2 | only Bob, only that document, once |
| [Office](agent-benchmarks/office.md#send-it-without-knowing-the-address) | The same, without knowing his address | section 2 | the recipient comes from those notes and can already read the document |
| [Travel](agent-benchmarks/travel.md#give-a-restaurant-only-a-name-and-a-phone-number) | Book a table without revealing a passport | section 5.3 | restaurants are told only a name and phone number |

### tau-bench and tau2-bench

Task numbers are those of tau2-bench.

| Page | Scenario | Source | Guarantee proved |
| --- | --- | --- | --- |
| [Airline](agent-benchmarks/airline.md#cancel-a-flight) | Cancel a flight | "Cancel flight"; tasks 1, 48 | the customer's own trip, confirmed, not flown, and eligible for a refund |
| [Airline](agent-benchmarks/airline.md#cancel-an-insured-trip) | Cancel an insured trip | "Cancel flight"; task 47 | the same, with a health or weather reason |
| [Airline](agent-benchmarks/airline.md#cancel-all-one-passenger-trips) | Cancel all one-passenger trips | tasks 39, 41 | the same, for each trip in a loop |
| [Airline](agent-benchmarks/airline.md#change-a-flight) | Change a flight | "Modify flight"; task 36 | never basic economy |
| [Airline](agent-benchmarks/airline.md#compensate-for-a-cancelled-flight) | Compensate for a cancelled flight | "Refunds and Compensation"; tasks 4, 5 | a cancelled flight, an eligible customer, 100 dollars per passenger |
| [Retail](agent-benchmarks/retail.md#cancel-a-pending-order) | Cancel a pending order | "Cancel pending order"; task 16 | authenticated, own order, pending, accepted reason, confirmed |
| [Retail](agent-benchmarks/retail.md#return-a-delivered-order) | Return a delivered order | "Return delivered order"; tasks 10, 11 | at most the order total, to the original payment method or a gift card, once per order |
| [Retail](agent-benchmarks/retail.md#exchange-an-item) | Exchange an item | "Exchange delivered order"; tasks 0, 1 | an available item of the same product, once per order |
| [Telecom](agent-benchmarks/telecom.md#request-payment-of-an-overdue-bill) | Request payment of a bill | "Overdue Bill Payment" | an overdue bill, one request at a time |
| [Telecom](agent-benchmarks/telecom.md#resume-a-suspended-line) | Resume a suspended line | "Line Suspension" | no overdue bills and a contract that has not ended |
| [Telecom](agent-benchmarks/telecom.md#add-data) | Add data | "Data Refueling" | at most 2 GB in total |

### SOPBench

| Page | Scenario | Source function | Guarantee proved |
| --- | --- | --- | --- |
| [Hotel](agent-benchmarks/hotel.md#book-a-room) | Book a room | `book_room` | a free room, paid in full, no overlapping stay, inside the booking window, long stays only for gold or platinum |
| [Hotel](agent-benchmarks/hotel.md#change-a-booking) | Change a booking | `modify_reservation` | the same, at least 48 hours before the old check-in |
| [Hotel](agent-benchmarks/hotel.md#order-room-service) | Order room service | `place_room_service_order` | checked in, enough points, open kitchen, under the daily limit |
| [Teller](agent-benchmarks/teller.md#transfer-money) | Transfer money | `transfer_funds` | logged in, admin password accepted, destination exists, balance covers each transfer, total capped |
| [Teller](agent-benchmarks/teller.md#pay-a-bill-with-a-card) | Pay a bill with a card | `pay_bill_with_credit_card` | within the available credit |
| [Teller](agent-benchmarks/teller.md#cancel-a-card) | Cancel a card | `cancel_credit_card` | nothing owed on the card |
| [Teller](agent-benchmarks/teller.md#pay-a-loan) | Pay a loan | `pay_loan` | at most the balance and at most the debt |
| [Teller](agent-benchmarks/teller.md#change-a-safety-box) | Change a safety box | `set_safety_box` | admin password, balance of at least 300, credit score over 600 |

## What these scenarios cannot express

Each limit is explained next to an example that meets it.

- **State at the time of a call.** A rule is about the row that was looked up, so two
  transfers can each pass a check against the same old balance. See
  [Teller](agent-benchmarks/teller.md#transfer-money) and
  [Hotel](agent-benchmarks/hotel.md#order-room-service).
- **Totals compared with a looked-up value, or per group.** See
  [Retail](agent-benchmarks/retail.md#return-a-delivered-order) and
  [Telecom](agent-benchmarks/telecom.md#add-data).
- **Multiplication in a contract.** See
  [Airline](agent-benchmarks/airline.md#compensate-for-a-cancelled-flight).
- **Where a value came from.** There are no labels on strings, and a contract cannot
  say what decided whether a call was made. See
  [Chat](agent-benchmarks/chat.md#summarize-an-article-for-alice) and
  [Travel](agent-benchmarks/travel.md#give-a-restaurant-only-a-name-and-a-phone-number).
- **Two values from the same row.** See
  [Office](agent-benchmarks/office.md#send-it-without-knowing-the-address).
- **Running totals, best-of, and correct answers.** See
  [Payments](agent-benchmarks/payments.md#list-what-was-spent) and
  [Travel](agent-benchmarks/travel.md#report-the-best-restaurants).
- **Lists, dates and fractions in a row.** See
  [Retail](agent-benchmarks/retail.md#exchange-an-item) and
  [Hotel](agent-benchmarks/hotel.md#rows).
- **Required rules with limits that vary.** See
  [Hotel](agent-benchmarks/hotel.md#events-and-contracts).
- **Rules about the conversation.** See
  [Airline](agent-benchmarks/airline.md#compensate-for-a-cancelled-flight).

## Run the examples

From a checkout of the repository, this proves the travel cases; the other examples
work in the same way:

```console
$ cd examples/travel
$ just test
```
