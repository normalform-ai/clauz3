# Meeting notes example (Google Docs)

"Create a meeting-notes doc titled for today's design review and append an
agenda." The program uses the bundled Google Docs service
(`stdlib:google_workspace`, domain `google_workspace/docs`) directly; the
example has no trusted layer of its own. See the
[Google Workspace library](../stdlib/google_workspace.md) for every effect and
contract.

## The program

{{ include_file("examples/meeting-notes/cases/meeting_notes_pass.py") }}

It proves three guarantees:

- `only_new_docs()`: every edit targets a document `create_doc` made in this
  run. `Doc` is a sealed row whose `origin` only the trusted effects set, so
  the program cannot pass an existing document off as a new one.
- `titles_start_with("Meeting notes: ")`: the title follows the agreed
  pattern. `only_titles([...])` pins exact titles instead.
- `docs_created_at_most(1)`: one document per run.

Nothing is shared and no permission changes, whatever the program says: the
library has no tool that could, which its manifest states and its tests pin.
There is no contract for it, because one that holds for every program would
constrain nothing.

## Refuted variants

Appending the agenda to an existing document, looked up with `open_doc`,
breaks `only_new_docs()`:

{{ include_file("examples/meeting-notes/cases/edit_existing_fail.py") }}

A title outside the pattern breaks `titles_start_with`:

{{ include_file("examples/meeting-notes/cases/wrong_title_fail.py") }}

One document per attendee can create two, breaking `docs_created_at_most(1)`:

{{ include_file("examples/meeting-notes/cases/one_per_attendee_fail.py") }}

## Tests

`tests/test_google_docs.py` pins each case's conclusion and runs the
pass case against the library's fake `gog`, checking that it creates one
document and appends the agenda. Nothing calls Google. From
`examples/meeting-notes`, `just test` lints the Docs effects and proves the
cases.
