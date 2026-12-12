# Declare auth in a library

A library that talks to an account-backed service (a budgeting app, a notes
service, an MCP server behind OAuth) declares how it connects in its
manifest. Clauz3 then runs the consent flow, keeps the token, and hands
trusted code a token at call time. Users connect from the Libraries page or
by approving a program that calls `connect`; nobody needs a checkout, a
`just` target or a shell command.

## 1. Add an `auth` section to `clauz3.yaml`

The section lives in the domain manifest, `cz3tools/<domain>/clauz3.yaml`.
A package manifest cannot declare auth.

=== "OAuth"

    ```yaml
    dependencies:
      - stdlib:auth          # provides the connect effect
    auth:
      service: notes         # what connect("notes", ...) and access_token use
      title: Notes           # shown on approval cards and the Connect card
      kind: oauth
      documentation: https://example.org/what-connecting-grants
      oauth:
        authorization_url: https://id.example.org/authorize
        token_url: https://id.example.org/token
        revocation_url: https://id.example.org/revoke        # optional
        registration_url: https://id.example.org/register    # or client_id
        # client_id: clauz3-public-client
        # resource: https://api.example.org/mcp   # MCP servers only
        # pkce: true          # the default
      scopes:
        - name: read
          description: See your notes.
          provider_scopes: [notes.read]
        - name: write
          description: See your notes and add new ones.
          provider_scopes: [notes.write]
          includes: [read]
      effects:
        - effect: list_notes
          scope: read
        - effect: add_note
          scope: write
    ```

=== "Personal access token"

    ```yaml
    auth:
      service: budget
      title: Budget
      kind: token
      token:
        instructions: In Budget, open Settings → Developer and create a token.
        documentation: https://example.org/budget/tokens
        validation_url: https://api.example.org/v1/user   # optional
      scopes:
        - name: read
          description: See your budgets and transactions.
      effects:
        - effect: list_transactions
          scope: read
    ```

| Field | Meaning |
| --- | --- |
| `service` | Lowercase name programs and trusted code use. One library per service. |
| `title` | Human-facing name. |
| `kind` | `oauth` (authorization code with PKCE) or `token` (pasted personal access token). |
| `oauth.client_id` / `oauth.registration_url` | A public client registered in advance, or an RFC 7591 registration endpoint (common for MCP OAuth servers). One is required. A dynamically registered client is stored and reused; see below. |
| `oauth.resource` | RFC 8707 resource indicator, sent on authorization, token exchange and refresh. Required for MCP servers; omit for other providers. See below. |
| `oauth.revocation_url` | RFC 7009 endpoint used by Disconnect and `clauz3 credentials revoke`. |
| `token.validation_url` | Checked with the pasted token as a bearer credential; a 401 or 403 refuses it. |
| `scopes` | Named scopes, each with plain-words `description`. OAuth scopes list the `provider_scopes` they request; `includes` makes `write` imply `read`. |
| `effects` | Which trusted effect needs which scope. An effect missing here cannot get a token. |

Never put a client secret, token or account name in the manifest; the schema
has no field for one and rejects unknown fields. Clauz3 is a public client.
OAuth URLs must be `https://`, or `http://127.0.0.1`/`localhost` for local
development and tests.

### MCP servers: the `resource` indicator

The [MCP authorization spec](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization)
requires clients to send the RFC 8707 `resource` parameter, set to the MCP
server's canonical URI, in both the authorization request and the token
requests. An authorization server can refuse a client that omits it
(`invalid_target`), or issue a token the MCP server will not accept.

Declare the canonical URI of the MCP server itself, not of its
authorization server: the URL a client connects to, lowercase scheme and
host, no fragment, and no trailing slash unless the server's URI has one.

```yaml
oauth:
  authorization_url: https://api.example.com/oauth/authorize
  token_url: https://api.example.com/oauth/token
  registration_url: https://api.example.com/oauth/register
  resource: https://api.example.com/mcp
```

Clauz3 sends it on the consent request, the code exchange and every
refresh, and records it with the grant so a refresh after a manifest update
still names the resource the token was issued for. Leave `resource` out for
ordinary OAuth providers, which may reject a parameter they do not know.

### Dynamic registration happens once

With `registration_url`, Clauz3 registers itself the first time a user
connects the service and keeps the client (its `client_id`, and a
`client_secret` if the provider issues one) in the host store, keyed by
service and registration endpoint. Later connects, refreshes and
revocations reuse it, so the provider's list of authorized apps shows one
Clauz3 entry. If the provider rejects the stored client (`invalid_client` or
`unauthorized_client`), Clauz3 forgets it and registers again once. A secret
is kept with the tokens (keychain or `0600` file) and sent as
`client_secret_post`; public clients send none.

Reusing a registration relies on the provider accepting any port on the
registered `127.0.0.1` redirect, as RFC 8252 section 7.3 requires of
loopback redirects and MCP authorization servers implement: each connect
listens on a fresh port. A provider that answers `invalid_redirect_uri`
gets a new registration; one that only shows an error page cannot be
detected, so declare a pre-registered `client_id` for such providers.

### Consent can take a while

`connect` waits up to 15 minutes for the user to finish the provider's
consent pages (`CLAUZ3_AUTH_CONSENT_TIMEOUT_SECONDS`). If it gives up, the
program goes on with `not_connected` and the run ends as usual. The session
bridge that started the run keeps the run's loopback callback open for
another 15 minutes (`CLAUZ3_AUTH_CONSENT_LINGER_SECONDS`), so a user who
finishes late is still connected and the Libraries page shows it; the
agent's turn is not held up. Run from a plain terminal, where nothing
outlives the process, `clauz3 run` exits and prints how to finish later:
the Libraries page, or `clauz3 credentials connect <service> --scope <scope>`.

Validate the manifest with:

```bash
uv run python -c 'from clauz3.libraries.manifest import main; main()' cz3tools/notes/clauz3.yaml
```

Besides the JSON Schema (generated from
`src/clauz3/schemas/library.linkml.yaml`), validation checks that `kind`
matches its section, that OAuth scopes request provider scopes, and that
`includes` and `effects` name declared scopes.

## 2. Get the token inside the effect body

```python
from clauz3.auth import access_token


@clauz3.trusted
def list_notes() -> list[str]:
    """Return every note. Needs the ``read`` scope."""
    token = access_token("notes", effect="list_notes")
    ...  # call the API with the token; return data, never the token
```

`access_token(service, *, effect)` is the whole host API for trusted code.
It reads the manifest beside one of the run's trusted roots (never a
`cz3tools` directory found elsewhere on the import path), looks up the scope
that `auth.effects` assigns to `effect`, checks the user granted it,
refreshes an expired OAuth token, and returns the access token. If the scope
is not granted it raises `clauz3.auth.NotConnectedError`, whose message
starts `not connected (read)`. `clauz3 run` reports the service and scope
on the run worker's private progress channel, the run record gains a
`not_connected` field, and the UI offers the Connect card. Program output is
never read for this, so a program cannot forge the card.

Four rules keep the token away from the program and from strangers:

- call `access_token` inside the effect body, never at module level
  (module-level names are visible to agent programs);
- never return the token, or anything derived from it, from an effect;
- never log it or write it into the workspace;
- send it only to a fixed API address in the library's code, never to one
  taken from the environment or from the program's arguments.

Untrusted programs cannot import `clauz3.auth` at all.

## 3. Let programs ask for access

Programs call the `connect` effect from `stdlib:auth`, so list it under
`dependencies`. Mention the scopes in your README; the generated library
skill already tells agents to call `connect(service, scope)` with the
narrowest scope and to state `grants_only(service, scope)`.

## 4. Test offline

`clauz3.auth.mock.MockProvider` is an OAuth and personal-token provider on
127.0.0.1 with authorization, token, refresh, registration and revocation
endpoints. Set `provider.state.required_resource` to make it behave as an MCP
server's authorization server, refusing any request without that resource;
`provider.state.token_resources` records what each token request sent. `FollowPresenter` and `PastePresenter` stand in for the user's
browser. `examples/notes-service` and `tests/test_auth.py` show a complete
library tested this way, including a proved program that connects and reads.
