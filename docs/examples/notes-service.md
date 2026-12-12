# Notes service example

A library for a notes service that connects with OAuth. It shows every part
of [manifest-declared auth](../how-to/declare-auth.md): the manifest's
`auth` section, effects that fetch a token from the host at call time, and
programs that ask for access with `connect` under a guarantee. The provider
is the offline mock in `clauz3.auth.mock`, so no real account is involved.

## Manifest

{{ include_file("examples/notes-service/cz3tools/notes/clauz3.yaml") }}

## Trusted module

`list_notes` needs the `read` scope and `add_note` needs `write`. Each asks
`access_token` for a token inside its body and never returns it.

{{ include_file("examples/notes-service/cz3tools/notes/trusted/effects.py") }}

{{ include_file("examples/notes-service/cz3tools/notes/trusted/contracts.py") }}

## Cases

The pass case asks for read access only and reads once; its guarantee
`grants_only("notes", "read")` reaches the approval card as "Asks you to grant notes read access, and no new access beyond it."

{{ include_file("examples/notes-service/cases/read_only_pass.py") }}

The fail case states the same guarantee but asks for write access. The
prover refutes it, so it never reaches approval.

{{ include_file("examples/notes-service/cases/requests_write_fail.py") }}

To try it by hand, start the mock provider on the address the manifest
names with `uv run python -m clauz3.auth.mock` (127.0.0.1:8719).

`tests/test_auth.py` runs the pass case end to end against the mock
provider: the program connects, the effect gets a token, and the notes come
back while the token stays in the host's store.
