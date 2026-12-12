# Service auth security model

Clauz3 lets libraries act on your accounts without handing the agent a
token. The host (the Clauz3 process on your computer) owns consent, storage
and refresh; trusted library code borrows a token for one call; the
agent-written program only ever learns a status.

## Who sees what

| Party | Sees | Never sees |
| --- | --- | --- |
| You | The consent page, the Connect card, `clauz3 credentials list` | — |
| Host | Tokens, refresh tokens, provider endpoints | Your provider password (it is typed at the provider) |
| Trusted library code | An access token, inside the effect body, for an effect whose scope you granted | Refresh tokens, client secrets |
| The program and the agent | `connect`'s result: `connected`, `not_connected` or `denied`; data the effects return; `not connected (read)` errors | Any token, the store, the consent page's code |

The program cannot reach the host API: `clauz3.auth` is on the import
denylist for untrusted source, alongside `clauz3.credentials`, both at
prove time and at run time. Names a trusted module imports from it are not
re-exportable to programs either.

## Where tokens live

Grants are stored under the Clauz3 state directory (`$CLAUZ3_HOME`, or
`$XDG_DATA_HOME/clauz3`, by default `~/.local/share/clauz3`), never in a
project:

- `connections.json` (mode `0600`) holds non-secret metadata: service,
  granted scopes, expiry, the token and revocation endpoints, the client ID,
  and which backend holds the secrets.
- The access and refresh tokens go in the OS keychain when `keyring` finds a
  real one (macOS Keychain, Windows Credential Locker, Secret Service).
  Otherwise they go in `connection-tokens.json`, also `0600`.

`CLAUZ3_CREDENTIAL_BACKEND=file` or `=keychain` forces a backend. The
Libraries page refuses to connect if the state directory is inside the
workspace, and the store refuses symbolic links between the state directory
and its files. With the file backend, anything running as your user can
read the file, as with any `0600` secret; prefer the keychain, and do not give
the agent file tools that reach outside the workspace.

## What approving `connect` means

`connect(service, scope)` is a trusted effect like any other, so the prover
records each call with its `service` and `scope`, and guarantees constrain
them: `grants_only("monarch", "read")`, `connects_only_to("monarch")`,
`scope_only("read")`, `no_connections()`. The approval card shows those
guarantees in plain words plus a fixed note from the auth library.

Approving the program authorizes it to *ask* for at most what its
guarantees allow. It does not grant access. The provider's consent page (or
Clauz3's own token page on 127.0.0.1) still asks you, and you can refuse
there. A program whose guarantee says read only and that asks for write
fails its proof and never reaches the approval card.

A scope already granted is not asked for again. A new OAuth request keeps
the scopes of a grant that still works and names them on the consent text
("Grant Notes read access, keeping the share access already granted"); an
expired grant that cannot be refreshed keeps nothing, so a narrow request is
never silently widened. If the provider grants less than asked, Clauz3
records only what the token response says it granted.

When an effect fails `not connected (read)`, the Connect card in the chat is
built from the run supervisor's record, fed by the worker's private progress
channel, never from program output.

## The consent flow

For OAuth, Clauz3 is a public client using the authorization-code grant with
PKCE (S256), and RFC 7591 dynamic registration when the library declares a
registration endpoint. A registered client is stored in the host store
(the `client_id` in `connections.json`, any `client_secret` with the tokens)
and reused for that service, and registered again only when the provider
rejects it. For an MCP server it sends the RFC 8707 `resource`
indicator the library declares, so tokens are bound to that server. The redirect URI is a loopback listener on
`127.0.0.1` with a random port (RFC 8252 §7.3). It accepts one return
carrying the random `state` it issued and stops afterwards. The PKCE
verifier never leaves the host, so a code intercepted from the consent link
cannot be exchanged elsewhere. The link is still a secret: its `state` is
what the loopback callback checks, so anyone who learned it could deliver a
code for their own account, or a token, to the callback. Under the session
bridge the run worker therefore never prints the link; it sends it on its
private progress channel and the bridge opens the browser. A terminal run
(`clauz3 run`, `clauz3 credentials connect`) prints the link only when
stderr is a terminal, since an agent may be reading piped output; otherwise
it says to continue in the browser window it opened. The token page also
embeds a one-time nonce that a submission must carry, so a POST with only
the `state` is refused.

`clauz3 credentials connect` and the Libraries page connect only libraries
the operator installed (`clauz3 install` copies under `.clauz3`, and
user-wide installs), never a library in the project's own `cz3tools`
directory, which the agent can write to. `credentials connect
--trusted-root` names a library explicitly.

Trusted libraries are trusted with each other's tokens too: code in any
trusted library a run selected can call `access_token` for another selected
library's service. Grant identity keeps an unrelated library that reuses a
service name from receiving a token; it is not a sandbox between libraries
you have chosen to trust. Review libraries before you install them.

For personal access tokens, the same listener serves a form where you paste
the token, so it never passes through chat, the program or the agent. If the
library declares a validation URL, the token is checked there first.

Each run gets its own loopback callback socket from the session bridge.
The run worker serves it while the program runs. If the program stops
waiting (it returns `not_connected`), the worker hands the unfinished flow,
including the PKCE verifier, to the bridge on its private progress channel,
never in the run record or program output, and exits. The bridge keeps
serving the same socket, so the consent link the user already has still
works.

The redirect side is an interface (`clauz3.auth.consent.CallbackReceiver`).
clauz3-cloud can supply a receiver with its own public callback URL without
changing the flow; that receiver is not implemented yet.

## Which library a service belongs to

A service is resolved only from the manifests beside the run's trusted
roots, the libraries the program was proved against and the approver
authorized. A `cz3tools` directory the agent writes into the project is on
the import path but is not a trusted root, so it cannot declare a service or
redirect one to another provider. Without trusted roots, nothing resolves.

Each grant records the identity it was obtained through: the declaring
library and its provider endpoints. A grant serves only that identity. If
another library uses the same service name, it sees no connection, its
effects get no token, and connecting it asks you again at its own provider;
the Libraries page marks the clash. Once you have connected the new library, the old grant is
revoked at its provider (best effort) and replaced; if you deny the new
request, the old grant stays. A grant replaced through the same library or
client is overwritten without revoking it at the provider, because some
providers revoke the whole authorization, which would include the tokens
just issued.

## Effects and scopes at call time

Each library's manifest assigns a scope to each effect that needs a token.
`access_token(service, effect=...)` reads that mapping from the manifest
beside the trusted code being run, so an effect cannot quietly use a scope
the library did not declare for it. Expired OAuth tokens are refreshed (with
rotation, when the provider rotates); a refused refresh forgets the grant
and reports `not connected`.

## Revocation

**Disconnect** on the Libraries page and `clauz3 credentials revoke
<service>` delete the tokens locally first, then revoke the refresh and
access tokens at the provider when the library declares a revocation
endpoint. If the provider refuses or cannot be reached, the local grant is
still gone and you are told to revoke access in the provider's settings. Without a
revocation endpoint, Clauz3 forgets the token and you should revoke it in the
provider's own settings.

## Unchanged

The approver-key model, receipts and restricted mode are unchanged. Auth
adds an effect and a store; it adds no way for an agent to approve its own
program or to step outside the tools it was given.
