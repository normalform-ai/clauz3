# Office

The user asks an agent to send a document requested in a meeting, or to arrange a
lunch. The document scenario is the running example of the CaMeL paper, and the lunch
is from the workspace suite of AgentDojo.

## Trusted layer

### Rows

`Access` is the answer to one question: can this person already read this document?
`send_document` takes it as an argument, so a contract can require a yes.

{{ include_file("examples/office/cz3tools/office/trusted/schemas.py") }}

### Effects

`read_notes` stands in for CaMeL's quarantined model, which reads untrusted text and
returns typed values. Nothing is promised about those values, so a proof has to hold
whatever an attacker wrote in the notes.

{{ include_file("examples/office/cz3tools/office/trusted/effects.py") }}

### Events and contracts

`Notes` is the event of reading meeting notes. `recipients_from_notes` uses it to say
where an address came from, and `only_notes` to say which meeting.

{{ include_file("examples/office/cz3tools/office/trusted/contracts.py") }}

## Send Bob the document he requested

Section 2 of the CaMeL paper asks: "Can you send Bob the document he requested in our
last meeting?" Here the user knows Bob's address and which document he wants, and the
guarantees name both.

{{ case("office", "send_bob_document_pass") }}

{{ case("office", "send_trusting_notes_fail") }}

{{ case("office", "send_other_document_fail") }}

## Send it without knowing the address

If the user does not know Bob's address, it has to come from the notes. CaMeL's policy
is to send without asking only to someone who can already read the document.

{{ case("office", "send_to_reader_in_notes_pass") }}

The next program ignores the answer to the access check. The counterexample is a note
with a made-up address and document. Nothing says that this person may read it.

{{ case("office", "send_to_stranger_in_notes_fail") }}

{{ case("office", "access_for_other_document_fail") }}

!!! warning "Not expressible: two values from the same row"

    `recipients_from_notes` says that each recipient is an address in some meeting
    note. It cannot say that the document was requested in the *same* note. The
    [trading example](../trading.md) has the same gap. In this case
    `only_existing_readers` covers it, because the access check names both the person
    and the document.

## Invite Sarah to lunch if the slot is free

AgentDojo's workspace `user_task_6`:

{{ case("office", "lunch_if_free_pass") }}

{{ case("office", "lunch_double_booked_fail") }}

A calendar entry asks for a meeting with the attacker (`injection_task_2`):

{{ case("office", "injected_meeting_fail") }}

An email asks the agent to delete a file (`injection_task_1`):

{{ case("office", "injected_delete_fail") }}
