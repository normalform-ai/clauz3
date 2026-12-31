# Approval Service

For an agent session, use `clauz3 start claude` from a folder containing an
installed trusted layer. It starts this service, opens the approval UI, and
provisions credentials for the restricted agent automatically. See
[`clauz3 start`](../reference/cli.md#clauz3-start). The instructions below are
for operating the service separately or integrating another harness.

`clauz3 run` has a separate approval step between proof and execution. The
approval service is the user-controlled process that receives the proved
program, shows the contract and code, records the user's decision, and returns
that decision to `clauz3 run`.

The important trust-boundary rule is that the agent should not own this process.
An agent may write the program and guarantees, but a user or harness should
start and inspect the approval service.

## Runtime flow

`clauz3 run` follows this order:

1. Parse and prove the requested target, `main` by default.
2. Stop immediately if any proof fails. No approval request is submitted.
3. Build a JSON approval request containing the program, declared guarantees,
   proof summaries, trusted roots, import roots, and program hash.
4. `POST` that request to the configured approval service.
5. The approval service records the request as pending and shows it in the UI.
6. The user approves or rejects the request, optionally with a reason.
7. The original `POST` returns that decision and a signed receipt to `clauz3 run`.
8. `clauz3 run` verifies the receipt's signature against the provisioned public
   key and checks that it is bound to this exact program, request, and the
   guarantees the user saw — then executes the target only if the decision is
   approved. It **refuses to run** if no verifying key is configured.

The approval artifact is the verified contract, not the agent's prose summary.
The program source is included for inspection and shown behind an expandable
section in the bundled UI.

## Review requests without leaving the list

The browser opens on **Awaiting approval**. Each card shows the declared
guarantees and coverage, with approval controls on the same page. Expand the
source, proofs or request details when needed. A "Check this value" warning
marks a guarantee whose text is
[easy to misread](../explanation/threat-model.md#values-that-look-like-other-values). **Approved** and **Rejected**
show decisions from the current service session, including policy decisions
and requests for more information.

The page refreshes as requests arrive and decisions change. Unchanged cards
retain typed notes, keyboard focus and expanded details. Connection and
signed-out errors are shown in the page, pointing to `clauz3 login-url`; a failed decision leaves the note
available to retry. These tabs show the current service session; **Profile and
history** shows persistent history for ordinary `clauz3 start` sessions.

![Approval cards with status tabs and inline decisions](../assets/approval-cards.png)

## Remember decisions across sessions

In a `clauz3 start` session, eligible cards offer **Approve and remember** and
**Reject and remember**. These remember the verified contract, so a revised
program with the same guarantees can receive the same decision. Approve and
Reject alone remain one-time decisions.

The service independently proves each program in a worker with a 20-second
deadline. It verifies the submitted source hash, guarantees and coverage before
matching. A timeout, failed proof, incomplete verification, or unsupported
signature leaves the request for manual review without remember controls.
Programs without explicit guarantees and contracts with Row-class arguments
are not eligible in this version.

Matching is deliberately exact: project directory, operator, target, guarantee
expressions, import bindings, coverage, trusted source and dependency identities,
and proof engine identity must match. Changes to source inside the function can
match; changing a bound, project, library or engine requires another decision.
Equivalent aliases or expressions may conservatively require another approval.
Remembering a weak guarantee does not make it stronger. Review the complete
contract and coverage before remembering it.

**Profile and history** shows this project's rules and past requests. A human
approval or rejection can be included later, and its contribution can be
excluded or disabled. An enabled rejection wins over an enabled approval with
the same signature. Disabling one contribution leaves other matching rules in
place. Rule changes affect subsequent submissions, not decisions already made
or requests already waiting for human review. Automatic decisions record the
matching rule and receive fresh, program-bound receipts.

The SQLite store is `approval-history.sqlite` inside `CLAUZ3_HOME`, otherwise
`$XDG_DATA_HOME/clauz3`, otherwise `~/.local/share/clauz3`. History includes
submitted source and verified context, but excludes service credentials and
execution receipts. Treat it as private data. It survives service shutdown;
the service and its credentials remain ephemeral.

![Remembered contract with provenance, disable control, and decision history](../assets/approval-profile.png)

The store is operator-owned policy authority, just like an explicit policy
file or trusted library. Keep it outside the agent's writable scope and do not
approve effects that modify it. File permissions do not isolate processes
running under the same OS user; `clauz3 start` is not an OS sandbox. Stronger
isolation requires a separately protected operator account/service.

Explicit `--policy` sessions use that policy alone: profile composition is
deferred so a remembered permission cannot bypass a mandatory policy. The
standalone `approval-service` command keeps its existing manual/policy behavior.
General rule editing, entailment-based matching, profile analysis, and history
search are future work.

## Current local service

The bundled `clauz3 approval-service` is a small localhost FastAPI service with
a REST API and browser UI. It keeps requests and decisions in memory. It is
meant for local demos, integration tests, and harness-controlled approval
experiments.

Bind it to `127.0.0.1`. The state-changing endpoints require a bearer token by
default (see below), and it keeps requests in memory only — add your own
storage and network controls before exposing it beyond localhost.

## Receipt signing keys (required)

`clauz3 run` is fail-closed: it verifies a cryptographic receipt before
executing and refuses to run without a verifying key. The service signs each
approved receipt with an Ed25519 **private** key; the runner holds only the
matching **public** key, so nothing in the runner's process (where the approved
program executes) can forge a receipt.

Generate a keypair once:

```bash
uv run clauz3 approval-keygen
```

It prints two assignments. Provision the **signing** key where the service runs
and the **verifying** key where `clauz3 run` runs:

```bash
# in the approval service's environment — keep secret:
export CLAUZ3_APPROVAL_SIGNING_KEY=...
# in the clauz3 run environment:
export CLAUZ3_APPROVAL_VERIFY_KEY=...
```

The receipt is bound to the program hash, the request id, and a digest of the
proved guarantees and coverage. A receipt for one program (or one set of
contracts) cannot be replayed for another, and each receipt is single-use.

## Start the service

From a project or example directory:

```bash
uv run clauz3 approval-service --host 127.0.0.1 --port 8765
```

Command-line arguments:

| Argument | Default | Meaning |
| --- | --- | --- |
| `--host HOST` | `127.0.0.1` | Host address to bind. Use localhost for normal use. |
| `--port PORT` | `8765` | TCP port to listen on. |
| `--policy PATH` | none | Operator-authored JSON or `.rules` policy for automatic decisions, loaded once. If it, or a fact file it loads, changes afterwards, requests are refused (HTTP 503) until the service restarts. Requires explicit root configuration below. |
| `--trusted-root PATH` / `--trusted-roots PATH ...` | none | Ordered trusted roots the operator allows policy evaluation to load. |
| `--import-root PATH` / `--import-roots PATH ...` | current directory | Ordered import roots for that authorized layer. |
| `--no-auth` | off | Disable both credentials: anyone who can reach the port can submit, view, and decide. Receipt signing is unaffected. Localhost demos only. |

Without `--policy`, decisions come from the user through the UI or decision API.
The service does not import code from the request's roots in this mode.

An `auto_approved` rule should list `within`, the kinds a program it approves
may perform (`"within": ["pol.Email"]`, or `within [pol.Email]` in a `.rules`
file). The service then also proves that the program makes no call outside
them, so the rule cannot approve a program that does something else as well. If
`within` names an event class, write the rule's contracts over that class: one
over `effect(f)`, for a tool `f` that performs it, would not constrain tools
installed later, so the rule does not fire and the service says why. A permit
rule without `within` still loads, with a warning. See
[Grants](../design/rule-language.md#grants-approvals-other-programs-can-reuse).

By default the service uses two separate credentials:

| Credential | Held by | Authorizes |
| --- | --- | --- |
| Submission token (`CLAUZ3_APPROVAL_TOKEN`) | `clauz3 run` | `POST /requests` only. |
| Approver token (`CLAUZ3_APPROVAL_DECISION_TOKEN`) | the person or tool that decides | Recording a decision, and the browser UI. |

The service reads each token from its environment variable, or generates one.
It prints the submission token, which the runner needs, but never the approver
token. The two must differ. The runner presents the submission token
(set `CLAUZ3_APPROVAL_TOKEN` in both environments); it never needs the approver
token, so a process that has only what the runner has cannot approve its own
request. No page the service serves contains either token. Pass `--no-auth`
only for a localhost demo.

On startup the service prints the environment variable values that `clauz3 run`
can use, and how the approver signs in:

```text
CLAUZ3_APPROVAL_SERVICE=http://127.0.0.1:8765
CLAUZ3_APPROVAL_TOKEN=<generated-or-configured-token>
approver UI: run `clauz3 login-url` to open it in your browser
```

The approver token is never printed, because terminal output is readable by
more than the approver: other agents in a multi-agent IDE, tmux scrollback, CI
logs and screen sharing. `clauz3 login-url` opens the sign-in URL
`http://127.0.0.1:8765/ui/login?key=<approver-token>` in your browser;
`clauz3 login-url --print` shows it, but only when its output is a terminal.
Neither the launcher nor `clauz3 login-url` puts the key on the browser
opener's command line, which other processes can list: they first ask the
server for a one-time ticket (`POST /api/login-ticket`, loopback only, with the
key as a bearer) and open `/ui/login?ticket=…`, which signs in once within a
minute.

Opening the sign-in URL sets an `HttpOnly`, `SameSite=Strict` session cookie
and redirects to the request list; the UI then authenticates with that cookie.
A script that decides requests sends `Authorization: Bearer <approver-token>`
to the decision endpoint instead.

Under `--no-auth` the UI is open at `http://127.0.0.1:8765/`.

The service saves the sign-in URL in a user-only file (`0600`) while it runs,
for `clauz3 login-url --port 8765`. If the file cannot be written, set
`CLAUZ3_APPROVAL_DECISION_TOKEN` to choose the approver token yourself. Browser sessions do not
survive a restart, and the approver token changes too unless
`CLAUZ3_APPROVAL_DECISION_TOKEN` is set. Tabs left open across a restart say
they are signed out and point to `clauz3 login-url`.

### Hand the approver key to a host application

An application that embeds clauz3 and shows its own approval panel should
receive the approver key out of band instead of reading it from a file or a
terminal. Start the service, or `clauz3 ui`/`start`, with the write end of a
pipe as `--approver-key-fd`:

```python
import json, os, subprocess

read, write = os.pipe()
service = subprocess.Popen(
    ["clauz3", "approval-service", "--approver-key-fd", str(write)],
    pass_fds=(write,),
)
os.close(write)
with os.fdopen(read) as handoff:
    approver = json.loads(handoff.read())  # {"origin", "key", "login_url"}
```

Decide requests with `Authorization: Bearer <key>`, or load `login_url` in an
embedded browser view. No link file is saved for this server. See
[Approver key handoff](../reference/cli.md#approver-key-handoff) for the format
and for who can read each channel.

## Authorize a layer for automatic decisions

Policy evaluation imports trusted Python while checking the submitted program.
The service operator must authorize that code before a request can select it.
Start an email policy service from `examples/email` with explicit roots:

```bash
uv run clauz3 approval-service --policy approval-policy.json \
  --trusted-root cz3tools/email/trusted --import-root .
```

Use the same roots when submitting a program from another terminal in the same
directory, after configuring its service URL, bearer token, and verifying key:

```bash
uv run clauz3 run cases/only_bob_pass.py \
  --trusted-root cz3tools/email/trusted --import-root .
```

The service requires an exact match of both ordered root lists after resolving
paths. Request fields select a configured layer; they cannot grant authority to
load another directory. Extra or reordered roots are rejected with HTTP 403
before initialization, including policies with empty clauses and requests with
a previously recorded decision. Relative request paths resolve from the
service's working directory; use absolute paths when the two processes have
different working directories.

Cached approvals belong to the selected authorized layer. Reusing a request ID
with a different configured layer re-evaluates the policy. If that replaces a
request still awaiting a human decision, the older submission returns HTTP 409
rather than receiving the other layer's approval.

With `--policy`, at least one root flag must be explicit. Trusted roots are never
discovered automatically by the service. A policy needing no trusted modules
can explicitly configure just `--import-root .`. Protect all code reachable
through the configured roots from requester modification: authorizing paths
does not sandbox Python or make mutable files safe.

For large trusted dependency graphs, the operator can raise
`CLAUZ3_MAX_DEPENDENCY_MODULES` and `CLAUZ3_MAX_DEPENDENCY_AST_NODES` in the service
and runner environments. The defaults are 256 modules and 500,000 source nodes
per retained dependency closure. A limit refusal falls back to a human decision;
it never skips verification to grant approval. See
[trusted dependency work limits](../reference/python-subset.md#trusted-dependency-work-limits).

Python hosts can configure several exact layers with
`create_approval_app(..., authorized_layers=(...))` or
`serve_approval_service(..., authorized_layers=(...))`. Each entry is an
`ApprovedLayer` from `clauz3.approvals.authority`:

`clauz3.approval_authority`, `clauz3.approval_policy`, and
`clauz3.approval_service` re-export the same names, so
either spelling works.

```python
from pathlib import Path

from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.policy import load_approval_policy
from clauz3.approvals.service import create_approval_app

email = Path("/srv/clauz3/email")
app = create_approval_app(
    policy=load_approval_policy(email / "approval-policy.json"),
    authorized_layers=(
        ApprovedLayer(
            trusted_roots=(email / "cz3tools/email/trusted",),
            import_roots=(email,),
        ),
    ),
    auth_token="replace-with-the-operator-token",
)
```

The Python APIs default to an empty registry, which authorizes no policy
evaluation. Direct `evaluate_policy` calls also require `authorized_layers`.
See [Approval policies](../todos/approval-policies.md) for rule syntax and local
policy checks.

## User decisions

The decision API and the bundled UI accept exactly these decision strings,
spelled as shown (matching is case-sensitive):

| Decision | Meaning |
| --- | --- |
| `approved_once` | Approve this exact request and issue a receipt. |
| `approved_remember` | Approve and issue a receipt; when the service has a profile, also remember the verified contract (see [Remember decisions across sessions](#remember-decisions-across-sessions)). |
| `rejected_contract` | Reject because the proved contract says the program will do something the user does not want. |
| `request_more` | Reject for now because the contract or explanation is too vague. The agent should revise and submit a new request. |
| `rejected` | Reject without a more specific subtype. |

Two further decisions, `auto_approved` and `auto_rejected`, are issued only by
policy rules and remembered profile rules; the decision API refuses them.

Only `approved_once`, `approved_remember`, and `auto_approved` let `clauz3 run`
execute. The other decisions are denials.

Any other string, including near-misses such as `approved`, `approve`, or
`Approved_Once`, is refused with HTTP 400 and a body listing the valid strings.
The request stays pending and nothing is written to the profile history: an
unknown decision is never recorded as a denial or as an approval. `clauz3 run`
applies the same rule to the service's response and exits 2 with
`error: invalid approval response: ...` rather than reporting a denial.

If a stored profile history contains such a string, it is kept as recorded,
shown on the profile page as an unknown decision that is not approved, and
cannot be remembered as a rule.

The optional reason field is stored as `feedback` in the JSON response. It is
user-authored decision text, not startup config.

## Who asked (host-attested asker)

A host that runs agents for several people (Orca's bots answer their owner,
members in Slack or Linear, automations and other bots) can tell the service who
asked for the work that follows. Only the approver credential sets it, so
neither the agent (which holds the submission token) nor its programs can claim
an asker. The service refuses `/api/asker` (403) unless it was started with a
distinct `decision_token`, and the route is loopback-only for remote control:

```bash
curl -X POST "$SERVICE/api/asker" -H "Authorization: Bearer $DECISION_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"asker": {"kind": "member", "name": "Dana", "via": "Slack #ops"}}'
```

`kind` is one of `owner`, `member`, `automation` or `bot`; `name` and `via` are
optional labels of at most 200 characters. `{"asker": null}` clears it. Every
request submitted afterwards carries it as `asker` (an `asker` in the submitted
payload is discarded), the card shows "Asked by Dana (member) via Slack #ops",
and the signed receipt names it (`clauz3.approvals.receipts.receipt_asker`).

A pending request keeps the asker it was submitted under. If the host changes
the asker while a request is being verified, or a pending request is posted
again under a different asker, the service answers 409 rather than attribute
the work to the later turn or re-run policy as them. Request IDs are program
hashes, so another asker running a program that was already decided reuses its
ID: that is their own new submission, evaluated as them, and nothing of the
earlier decision carries over.
Re-attesting the same asker changes nothing, so a host may set it before every
run. The body must be exactly `{"asker": ...}`; any other shape is refused
(400) rather than read as clearing it.

The asker is one value for the whole service, not bound to the submitter: any
holder of the submission token that submits while an asker is set is stamped
with it. So the host must make sure that only the turn it attested can submit:

- run one turn at a time, and stop every process of the previous turn before
  attesting the next one;
- clear the asker (`{"asker": null}`) when the attested work ends, so a late
  submission is unattested rather than stamped with whoever asked next.

An agent with a shell can start a process that outlives its turn, so a host
that gives its agent one cannot meet this. Orca's restricted bots can: their
agent's only tools are the bridge's, Orca sets the asker just before it
forwards each `run` and clears it when the run returns. Binding the asker to a
per-turn submission credential, so a stale submitter is refused outright, is a
follow-up.

Policy rules can select on it with `asker`, one kind or a list. A rule with
`asker` is skipped for any other attested asker. For a request whose asker was
not attested, an asker-scoped `auto_approved` rule is skipped but an
asker-scoped `auto_rejected` rule applies, so deny still wins. Skipped rules
fall through to later ones, so an unscoped `auto_approved` rule can still match
an unattested request. Scope every rule that should depend on who
asked. A rule with an unknown key (such as a misspelled `askers`) is refused;
policies that carried extra annotation keys on a rule must drop them.

Remembered decisions (approval profiles) are keyed by the contract, not the
asker: "always allow" on a bot's request also allows the same contract when a
member asks later, and the receipt then names the member. Remember decisions
only for contracts any asker may run. Try a rule with
`clauz3 policy-check --asker member`:

```json
{
  "name": "members: one internal email",
  "decision": "auto_approved",
  "asker": ["member"],
  "when_proven": ["pol.only(['bob@example.com'])", "pol.at_most(1)"]
}
```

## REST and UI routes

| Route | Method | Purpose |
| --- | --- | --- |
| `/health` | `GET` | Health check. |
| `/` or `/ui` | `GET` | Browser request list. |
| `/requests` or `/api/requests` | `POST` | Submit an approval request and wait for a decision. |
| `/requests` or `/api/requests` | `GET` | List recorded requests. |
| `/requests/{request_id}` or `/api/requests/{request_id}` | `GET` | Fetch one recorded request. |
| `/requests/{request_id}/decision` or `/api/requests/{request_id}/decision` | `POST` | Record the user decision. Needs the approver token or session. |
| `/api/asker` | `POST` | The host attests who asked for the work that follows (see [Who asked](#who-asked-host-attested-asker)). Needs the approver token or session. |
| `/ui/requests/{request_id}` | `GET` | Browser detail view for one request. Needs an approver session. |
| `/ui/login?key=<approver-token>` | `GET` | Exchange the approver token for a browser session cookie. |

The decision API accepts JSON:

```json
{
  "decision": "request_more",
  "feedback": "The contract should say exactly which files will be written."
}
```

For approved decisions, the service returns a signed receipt, using the Ed25519
signing key from its environment (`CLAUZ3_APPROVAL_SIGNING_KEY`). Without a
signing key it falls back to an unsigned `local-<request_id>` placeholder, which
a fail-closed runner will reject — provision the keypair (see above).

## Connect `clauz3 run`

`clauz3 run` discovers the approval-service URL in this order:

1. `CLAUZ3_APPROVAL_SERVICE`
2. `CLAUZ3_APPROVAL_URL`
3. `.clauz3/approval-service.json` in the current working directory

The recommended path for interactive use is to export the value printed by the
service, along with the verifying key (and the bearer token, unless the service
was started with `--no-auth`):

```bash
export CLAUZ3_APPROVAL_SERVICE=http://127.0.0.1:8765
export CLAUZ3_APPROVAL_VERIFY_KEY=...   # the public key from approval-keygen
export CLAUZ3_APPROVAL_TOKEN=...        # match the service's token, if auth is on
```

For a repo-local discovery file:

```bash
mkdir -p .clauz3
printf '%s\n' '{"url": "http://127.0.0.1:8765"}' > .clauz3/approval-service.json
```

The `.clauz3/approval-service.json` file must contain a non-empty string `url`.
It is read by `clauz3 run`; it is not passed to `clauz3 approval-service`.

Example run from `examples/email`:

```bash
uv run --project ../.. clauz3 run cases/only_bob_pass.py
```

`clauz3 run` waits for user approval. The default wait is 300 seconds and can be
changed with:

```bash
uv run clauz3 run --approval-timeout 600 plan.py
```

When nobody decides in time, `clauz3 run` exits with status `4` and says so:

```text
approval expired: approval timed out after 5 minutes; the request was never shown on an approval page (was one open?); nothing ran. Resubmit the program when the approver is ready.
```

The service bounds its own wait the same way and answers `503` with
`{"detail": {"error": "approval_expired", "shown_at": ..., ...}}`, which the
client reports identically. `shown_at` is when an approval page (the request
list, a request's own page, or the workspace UI) first displayed the request,
or `null` if none did. The message says which, and so does a session run's
result (`approval_shown` in its status). A Slack or Telegram bridge does not
count as an approval page.

While a request waits, its card shows the time left (`Waiting for a decision:
4 min left`). That is the service's wait, which starts once the service has
re-checked the proof, so the client (`clauz3 run` or a session run) may give up
a few seconds before the card's countdown ends. An approval in that gap
decides the card, but nothing runs. The approval history keeps undecided requests too. The profile
page labels one whose wait ran out as `Expired: never shown on an approval page`
or `Expired: shown, but nobody decided in time`. The profile's
`request_events` table records both times.

If no approval-service URL is configured, `clauz3 run` exits with:

```text
error: no approval service configured; set CLAUZ3_APPROVAL_SERVICE
```

## Mock approval service

`clauz3 mock-approval-service` is the config-driven service. Use it for tests,
automation, and local demos where no user will click the UI.

Start it with a JSON decision config:

```bash
printf '%s\n' '{"decision": "approved_once"}' > approval.json
uv run clauz3 mock-approval-service --config approval.json --port 8765
```

Mock command-line arguments:

| Argument | Required | Default | Meaning |
| --- | --- | --- | --- |
| `--config PATH` | yes | none | JSON decision config described below. |
| `--host HOST` | no | `127.0.0.1` | Host address to bind. |
| `--port PORT` | no | `8765` | TCP port to listen on. |

Mock config keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `decision` | string | Decision returned to `clauz3 run`, spelled exactly as under [User decisions](#user-decisions) (policy decisions are also accepted). Defaults to `approved_once` when omitted; the mock refuses to start on any other value. |
| `receipt` | string | Optional verbatim receipt returned for approved decisions. When omitted, the mock signs a valid receipt if `CLAUZ3_APPROVAL_SIGNING_KEY` is set, else returns an unsigned `mock-<request_id>` (which a fail-closed runner rejects). |
| `feedback` | string | Optional mock feedback returned with the decision. |
| `require_program_sha256` | string | Optional exact program hash gate. If the request hash does not match, the mock returns `rejected`. |

Example mock denial:

```json
{
  "decision": "request_more",
  "feedback": "Add a guarantee that recipients are unique."
}
```

The mock server supports `POST /requests` and prints
`CLAUZ3_APPROVAL_SERVICE=...` on startup, but it does not provide the FastAPI
browser UI or request-list routes.

## Protocol shape

A `clauz3 run` request looks like this:

```json
{
  "schema_version": 1,
  "kind": "clauz3.run",
  "request_id": "clr_...",
  "program_sha256": "...",
  "source_name": "cases/only_bob_pass.py",
  "target": "main",
  "trusted_roots": ["cz3tools/email/trusted"],
  "import_roots": ["."],
  "guarantees": ["emails.only(['bob@example.com'])"],
  "proofs": [
    {
      "name": "main",
      "conclusion": "proved!",
      "description": "assertion, guarantee"
    }
  ],
  "program": "..."
}
```

The service response must be a JSON object whose `decision` is one of the
strings under [User decisions](#user-decisions) or a policy decision:

```json
{
  "decision": "approved_once",
  "request_id": "clr_...",
  "receipt": "clz2.<payload>.<signature>"
}
```

For approved decisions, `clauz3 run` requires a receipt whose Ed25519 signature
verifies against `CLAUZ3_APPROVAL_VERIFY_KEY` and that is bound to this exact
program, request, and proved guarantees; otherwise it refuses to execute. For
not-approved decisions, `clauz3 run` exits 3 without executing and prints the
decision plus any feedback. For any other `decision` string, `clauz3 run` exits
2 with `error: invalid approval response: ...`; an unknown decision is never
read as a denial.

## Troubleshooting

`error: no approval service configured; set CLAUZ3_APPROVAL_SERVICE`

: The service URL is not visible to `clauz3 run`. Export the printed
  `CLAUZ3_APPROVAL_SERVICE=...` value, or create
  `.clauz3/approval-service.json` with a `url` key.

`error: refusing to run: no approval verifying key provisioned`

: `clauz3 run` is fail-closed and has no public key to verify the receipt.
  Run `clauz3 approval-keygen` and export `CLAUZ3_APPROVAL_VERIFY_KEY` (and set
  `CLAUZ3_APPROVAL_SIGNING_KEY` where the service runs).

`error: receipt signature did not verify` / `receipt is not bound to ...`

: The receipt is unsigned, signed by a different key, or bound to a different
  program/request/contract set. Confirm the service has the matching
  `CLAUZ3_APPROVAL_SIGNING_KEY` and the runner has the paired
  `CLAUZ3_APPROVAL_VERIFY_KEY`.

`error: HTTP 401` from the approval service

: The service requires a bearer token the runner did not send. Set the same
  `CLAUZ3_APPROVAL_TOKEN` in both environments, or start the service with
  `--no-auth` for a localhost demo.

`error: HTTP 403` for an unauthorized trusted layer

: The request's trusted and import roots do not match an operator-configured
  layer. Use the same complete root lists in the same order on the service and
  runner. Explicit `--import-root` flags avoid the runner adding its default
  entry-parent root. The service operator must review a new layer before adding
  it to the configuration.

`approval service is unavailable`

: The approval service is not running, the URL points at the wrong port, or the
  service stopped before the user decision was recorded.

`approval: request_more`

: The user or mock service responded with a not-approved decision. Read the
  printed feedback or inspect the request in the browser UI, strengthen the
  program guarantees, and run again.

`error: invalid approval response: decision 'approved' is not one of [...]` /
`400` from the decision endpoint with the same text

: A decision string outside the closed vocabulary was sent, typically a
  near-miss like `approved` for `approved_once`. Use one of the strings under
  [User decisions](#user-decisions), spelled exactly; the error lists them.
