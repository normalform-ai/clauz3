<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/normalform-ai/clauz3/main/docs/assets/logo-lockup-dark.svg">
    <img src="https://raw.githubusercontent.com/normalform-ai/clauz3/main/docs/assets/logo-lockup.svg" alt="ClauZ3 — Static contracts for agent-authored Python" width="420">
  </picture>
</p>

# clauz3

[![PyPI](https://img.shields.io/pypi/v/clauz3.svg)](https://pypi.org/project/clauz3/)
[![Python versions](https://img.shields.io/pypi/pyversions/clauz3.svg)](https://pypi.org/project/clauz3/)
[![Docs](https://img.shields.io/badge/docs-normalform--ai.github.io%2Fclauz3-blue)](https://normalform-ai.github.io/clauz3/)

Static contracts for agent-authored Python.

Today an agent that wants to act in the world either asks you to click
"Allow" on every tool call, or gets a blanket grant like "may use email".
`clauz3` asks once, and asks a better question:

> This program will email only `bob@example.com`, at most once. **Approve?**

The agent writes a small Python program and attaches guarantees about its side
effects. A Z3-backed prover checks those guarantees against *every* branch of
the program before anything runs. You approve the guarantees; the program runs
only after that, all or nothing.

The guarantees are the thing the user is asked to accept. The program is still
available for inspection, but a user should not have to read every branch to
answer questions like:

- Will this email anyone other than Bob?
- Will this email the same person twice?
- Will this spend more than $500 in total?
- Will this write outside a sandbox?

Agents increasingly get work done by writing programs that call tools rather
than one tool call at a time. A program has structure a prover can reason
about; `clauz3` is built for that input. For how this compares with permission
prompts, sandboxes, guardrails, and runtime policy monitors, see
[How ClauZ3 compares](docs/explanation/comparison.md).

## See it in the browser

<p align="center">
  <img src="https://raw.githubusercontent.com/normalform-ai/clauz3/main/docs/assets/tutorial.gif"
       alt="The ClauZ3 browser workspace running the email approvals tutorial: a starter prompt asks for one mock email to bob@example.com, the agent submits a program, an approval card lists the proved guarantees (only bob@example.com, at most one email, unique recipients), the user approves, the program runs, and the decision appears in the approval history."
       width="880">
</p>

The [email approvals tutorial](docs/quickstarts/mock-email.md)
(`uvx clauz3 ui --tutorial`): the agent writes a program to send one mock
email, ClauZ3 proves its guarantees, and the program runs only after you
approve them. Time spent waiting for the agent is sped up.

## In one picture

Want to try it first? The browser-first quickstarts walk through
[mock email](docs/quickstarts/mock-email.md) and
[real file work](docs/quickstarts/real-files.md), with prompts, approval checks,
expected results, and terminal alternatives.

A run, end to end. The user asks: *"Book me a court on Saturday morning, $30
max, and tell Pat."* The agent writes a short program that loops over the free
slots the club returns, books the first one costing at most $30, emails Pat,
and stops. ClauZ3 proves its guarantees for *every* list of free slots the club
could return; the user approves the *guarantees*, not the code; only then does the Python interpreter run it,
calling the court booking service and the email API.

<p align="center">
  <img src="https://raw.githubusercontent.com/normalform-ai/clauz3/main/docs/assets/figure-tennis.svg"
       alt="UML sequence diagram of a ClauZ3 run for the tennis booking. The user asks the agent to book a Saturday-morning court for at most $30 and tell Pat. The agent submits a short program with four guarantees; ClauZ3 proves them for any list of free slots. The approval card shows only the four guarantees; the user approves and ClauZ3 verifies the signed receipt. The Python interpreter then runs the program, calling the court booking service to list Saturday's free slots and book one, and the email API to send one email. The result returns to the agent and the user."
       width="900">
</p>

The program is [`examples/tennis/cases/weekly_booking_pass.py`](examples/tennis/cases/weekly_booking_pass.py):

```python
from cz3tools.tennis.trusted import contracts as tennis
from cz3tools.tennis.trusted.effects import book, email, free_slots

import clauz3


# Book the first slot within budget, tell Pat, stop.
@clauz3.guarantee(tennis.max_bookings(1))
@clauz3.guarantee(tennis.max_price(30))
@clauz3.guarantee(tennis.only_day("saturday"))
@clauz3.guarantee(tennis.only_email("pat@example.com"))
def main() -> None:
    for s in free_slots("saturday", "08:00", "12:00"):
        if s.price <= 30:
            book(s, "saturday")
            email("pat@example.com", "Tennis at " + s.time)
            break
```

The approval card shows only its four guarantees: at most one booking, no
booked slot over $30, Saturday only, and email only to Pat.

```python
@clauz3.guarantee(tennis.max_bookings(1))
@clauz3.guarantee(tennis.max_price(30))
@clauz3.guarantee(tennis.only_day("saturday"))
@clauz3.guarantee(tennis.only_email("pat@example.com"))
```

If the agent forgets the `break`, the loop books every free slot within budget,
and the prover rejects the program with a counterexample: a club with two free
slots within budget
([`missing_break_fail.py`](examples/tennis/cases/missing_break_fail.py)).
Nothing runs. The [docs home page](https://normalform-ai.github.io/clauz3/)
walks through the example.

<sub>Editable vector source: <a href="docs/assets/figure-tennis.svg">docs/assets/figure-tennis.svg</a>.</sub>

## Current Shape

For chat, proof progress, and approvals in one browser workspace:

```bash
npm install -g @agentclientprotocol/claude-agent-acp@0.89.1
clauz3 ui claude
```

The local workspace uses ACP to host Claude and the existing Clauz3 MCP tools
to prove and execute actions. It includes streamed conversation, inline
approvals, proof diagnostics, a file browser, persistent conversation history,
approval profiles, and library management. In a fresh folder, **Libraries**
opens automatically: review an installation, select tools, and start a new
conversation. Claude must already be authenticated. See the
[UI reference](docs/reference/cli.md#clauz3-ui) for setup and session lifetime.

Try the bundled mock email tutorial without cloning this repository:

```bash
uvx clauz3 ui --tutorial
```

The tutorial uses a separate persistent workspace and sends no email. Your
agent still needs its normal setup and authentication. The top-left workspace
picker switches between recent folders and tutorials; **Reset tutorial** starts
the exercise over. See the [mock email quickstart](docs/quickstarts/mock-email.md).

For an agent session, run:

```bash
clauz3 start claude
```

This starts a localhost approval service, opens its private approval UI, and
launches Claude Code in the current folder with program submission,
installed-tool discovery, and read-only library search available. In an empty
project it offers a library chooser with a File work bundle preselected. It
provisions signing keys and separate
submission/approver tokens automatically, and stops the service when the agent
exits. Claude Code must already be installed and signed in. See the
[quickstart](docs/quickstart.md) and [start reference](docs/reference/cli.md#clauz3-start).

Both the UI and CLI support `claude`, `codex`, `agy` (Antigravity), `opencode`,
and `pi` on macOS and Linux. Claude and Pi support restricted sessions; Codex,
Antigravity, and OpenCode require explicit `--unrestricted` opt-in. See
[agent setup](docs/reference/cli.md#clauz3-ui) for optional runtimes and
authentication. In `clauz3 start claude`, `--unrestricted` enables native Claude
tools for debugging, with Claude's normal permission prompts; those tools can
bypass the clauz3 approval flow. Claude's browser integration remains restricted
and rejects `--unrestricted`.

Projects are split into two layers:

- trusted roots such as `cz3tools/email/trusted/`: small audited modules
  containing both side-effecting functions and reusable domain contracts. These
  are the environment contract: the prover trusts their signatures,
  `@clauz3.trusted` effect declarations, `@clauz3.requires(...)`
  preconditions, and `@contract` helper definitions.
- agent-authored code: ordinary Python that imports trusted functions and adds
  `@clauz3.guarantee(...)` decorators to the function being proved.

Trusted calls bottom out into symbolic effect facts. For example:

```python
import clauz3


@clauz3.requires(lambda addr, msg: "@" in addr)
@clauz3.trusted
def send_email(addr: str, msg: str) -> None:
    ...
```

A call to `send_email("bob@example.com", "hi")` creates a fact whose relation
name is `send_email`, whose fields are `addr` and `msg`, and whose condition is
the branch condition under which the call is reachable.

Domain logic can query those generated facts:

```python
from clauz3.spec import ContractSpec, contract, effect
from clauz3.spec import no_guarantees as core_no_guarantees

from cz3tools.email.trusted.effects import send_email

Email = effect(send_email)


@contract
def only(addresses: list[str]) -> ContractSpec:
    return Email.all(lambda e: e.addr in addresses)


@contract
def no_guarantees() -> ContractSpec:
    return core_no_guarantees()


@contract
def unique_recipients() -> ContractSpec:
    return Email.distinct(lambda e: e.addr)
```

Agent code then states guarantees in terms of that vocabulary:

```python
import clauz3
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email


@clauz3.guarantee(emails.only(["bob@example.com"]))
@clauz3.guarantee(emails.unique_recipients())
def main() -> None:
    send_email("bob@example.com", "hi")
```

A guarantee must be a call to a registered `@contract` helper with literal
arguments — see [the guarantee
grammar](docs/reference/python-subset.md#the-guarantee-grammar). Agent code
cannot supply its own predicate, so a guarantee is always a claim the trusted
layer defined and the user can look up.

Run the prover:

```bash
cd examples/email
uv run clauz3 prove \
  --trusted-root cz3tools/email/trusted \
  cases/only_bob_pass.py
```

For programs that combine domains, either repeat `--trusted-root` or pass
several roots with `--trusted-roots`:

```bash
uv run clauz3 prove plan.py \
  --trusted-roots cz3tools/email/trusted cz3tools/db/trusted
```

## Installing a trusted layer

Browse bundled and curated external libraries with `clauz3 libraries`, or search
with `clauz3 libraries email`. Results show dependencies and install commands;
listing never downloads or executes library code.

Library descriptions and setup guidance live in `cz3tools/<domain>/clauz3.yaml`.
An optional root `clauz3.yaml` (`kind: package`) shares prerequisites across
domains; installation snapshots that metadata beside each installed domain.
Legacy libraries with no manifests still install with a warning. A root package
manifest is optional, but declaring one requires valid domain manifests.
See [Library manifests and setup](docs/reference/library-manifests.md).

To start a new project from an existing one, copy its trusted `cz3tools/` layer
with `clauz3 install`. It accepts a local path, a `gh:org/repo` shorthand, or
a full git URL, and copies each `cz3tools/<domain>/` into the current project's
`.clauz3/cz3tools/`, keeping the project's top level clear:

```bash
# Bundled Gmail drafts and sending through gog
clauz3 install stdlib:google_workspace --skills

# Local path
clauz3 install /path/to/repo/examples/email

# GitHub shorthand (clones into ~/.cache/clauz3/sources/<sha>/)
clauz3 install gh:normalform-ai/clauz3-tools-autolabs

# Pin to a tag, branch, or sha for reproducibility
clauz3 install gh:normalform-ai/clauz3-tools-autolabs@v0.3.1

# Full URL (HTTPS or SSH)
clauz3 install git@github.com:normalform-ai/clauz3-tools-autolabs.git
```

Pass `--into <dir>` to target a different destination, `--force` to overwrite an
existing layer, and `--skills` to also generate
`.clauz3/skills/<domain>/SKILL.md` describing the installed effects and
contracts:

```bash
clauz3 install gh:normalform-ai/clauz3-tools-autolabs --into my-project --skills
```

Use `-g` / `--global` for a reusable user-wide installation, then select it into
individual projects:

```bash
clauz3 install -g stdlib:filesystem
clauz3 install global:filesystem
```

The second command copies `filesystem`, and any libraries it declares as
dependencies, into this project. Global installations are not automatically trusted by projects;
updating the global copy leaves existing project copies unchanged. The store
defaults to `~/.local/share/clauz3` (honoring `XDG_DATA_HOME` and `CLAUZ3_HOME`).

Authentication for git remotes uses your existing git configuration (SSH key
or credential helper); `clauz3` does not manage credentials itself. The remote
cache is keyed by the resolved commit sha; pinning to `@<sha>` hits a stable
entry forever, while ref-pinned or HEAD installs re-resolve on each call and
get a fresh cache entry whenever upstream moves. Override the cache location
with `CLAUZ3_CACHE`.

The install itself is a filesystem copy. Signing — so a user can verify the
installed layer matches what was attested upstream — is tracked in
[issue #47](https://github.com/cmungall/agent-deal/issues/47).

## Standard library tools

`clauz3` ships a small set of **real (non-mock) tools** under
[`src/clauz3/stdlib`](src/clauz3/stdlib). After `pip install clauz3`, install
one into the current repo with the `stdlib:` scheme:

```bash
clauz3 install stdlib:filesystem
clauz3 install stdlib:git
```

The bundled tools are located with `importlib.resources`, so this works the
same from a source checkout or an installed wheel. (A bare `clauz3 install
filesystem` also works as a shorthand.)

| Tool | Effects | Headline contracts |
| --- | --- | --- |
| [`filesystem`](src/clauz3/stdlib/filesystem) | `read_file`, `grep`, `find`, `write_file`, `copy`, `move`, `remove`, `chmod`, ... | `read_only`, `only_reads_files`, `only_reads_files_under`, `only_writes_files`, `only_writes_files_under`, `no_deletes` |

`filesystem` states its contracts over the events each tool performs, so one
policy covers every tool: `never_read_under` refuses `read_file`, `grep`, and a
`copy` or `move` from the forbidden path. See the full
[list of stdlib tools](src/clauz3/stdlib/README.md).

These differ from the `examples/` layers in two ways: their effect bodies do
real work (so the prover skips them but `clauz3 run` executes them), and their
proof cases live under `tests/cases/` with a `tests/Justfile` rather than at the
top level. `just stdlib` proves them all, or run one library's suite directly
with `clauz3 test stdlib:filesystem` (it invokes the library's `tests/Justfile`
with [`just`](https://just.systems)).

## Examples

The repo has twenty-six worked examples. The last ten in the table model
[scenarios from published agent benchmarks](docs/examples/agent-benchmarks.md):

| Example | Contracts | What it demonstrates |
| --- | --- | --- |
| [`examples/email`](examples/email) | `emails.only`, `emails.none`, `emails.no_guarantees`, `emails.unique_recipients`, `emails.content_length_at_most` | allowlists, explicit absence of guarantees, absence of effects, pairwise uniqueness, string length bounds |
| [`examples/bank`](examples/bank) | `bank.max_spend`, `bank.only_account`, `bank.max_payment`, `bank.only_from`, `bank.only_payee`, `bank.no_withdrawals` | numeric aggregation, field equality, absence of effects, and fixed-bound loop unrolling over trusted calls; paying a card from checking with a cap |
| [`examples/email-from-db`](examples/email-from-db) | `emails.addresses_from`, `db.only_table`, `db.only_where` | for-loops over trusted query returns, column-binding constraints |
| [`examples/text`](examples/text) | `text.length_between`, `text.must_not_contain`, `text.no_regex_metacharacters`, `text.only_edit_under`, `text.edit_length_at_most` | string-length bounds, required/banned substrings, regex-metacharacter safety before sending, and file-edit path/size policies |
| [`examples/http`](examples/http) | `http.host_only`, `http.no_posts` | an explicit relation grouping `http_get` and `http_post`, URL-prefix matching, and method-specific absence of effects |
| [`examples/trading`](examples/trading) | `trading.approvals_only_desk`, `trading.approvals_only_where`, `trading.stock_from`, `trading.shares_from`, `trading.orders_at_most` | a port of [Dogwood](docs/explanation/background.md#dogwood)'s temporal approval-gate policy: an order's stock and quantity must each come from *some* approval row queried with an `approved` filter (they are not yet pinned to the *same* row — see the walk-through) — the same gate expressed as provenance rather than as a window over event history ([walk-through](docs/examples/trading.md)) |
| [`examples/gh-triage`](examples/gh-triage) | `gh.comments_only_where`, `gh.urls_from` | source- and data-flow *provenance*: the comment-reading and archive-download tools stay fully general, but contracts pin every consumed comment to a members-only query and every download URL to a release asset posted by a repo member — neutralizing the [10K-repo GitHub malware campaign](docs/how-to/malware-repo-defense.md) that baits AI agents into downloading attacker payloads |
| [`examples/lims`](examples/lims) | `lims.only_plate`, `lims.total_pipette_volume_at_most`, `lims.only_instruments`, `lims.total_runtime_at_most`, `lims.no_hazard_sequence` | an autonomous-science analog of `bank`: numeric aggregation, allowlists, and substring guards over pipetting, instrument time, and oligo orders ([walk-through](docs/examples/lims.md)) |
| [`examples/home-automation`](examples/home-automation) | `home.temp_between`, `home.only_unlock_doors`, `home.all_doors_locked_at_end`, `home.grocery_budget` | everyday-stakes allowlists and budgets, plus [fluents](docs/reference/fluents.md) for end-state properties such as "every door is locked at the end" ([walk-through](docs/examples/home-automation.md)) |
| [`examples/cloud`](examples/cloud) | `cloud.cap_at_most`, `cloud.total_caps_at_most`, `cloud.never_remove_caps`, `cloud.all_services_capped_at_end` | [hard budget caps](https://simonwillison.net/2026/Oct/3/default-hard-budget-caps/) on agent deploys: per-service and total cap bounds, clamping a cap computed from an unbounded estimate, and a fluent for "no service left uncapped at the end" ([walk-through](docs/examples/cloud.md)) |
| [`examples/tennis`](examples/tennis) | `tennis.max_bookings`, `tennis.max_price`, `tennis.only_day`, `tennis.only_email`, `tennis.on_days`, `tennis.only_emails`, `tennis.never_email` | a weekly booking run from cron: loop over one trusted query's free slots (a sealed row), book the first within budget, email a partner, then `break`; the effect before the `break` counts at most once. `approval.rules` is the [rule-language](docs/design/rule-language.md) approval policy for it |
| [`examples/dining`](examples/dining) | `dining.max_bookings`, `dining.max_deposit`, `dining.only_on`, `dining.only_restaurants` | a first-match-then-`break` restaurant booking that, unlike `tennis`, asks a trusted `first_slot` once per row inside the loop; `only_restaurants` reads a field of the booked row argument |
| [`examples/datagate`](examples/datagate) | `dg.released_only`, `dg.min_cell_size`, `dg.only_datasets`, `dg.each_dataset_once`, `dg.egress_of_at_most`, `dg.threshold_budget`, `dg.never_egress` | guarantees over the fields of a row argument, bare row returns and sealed rows: only data a trusted `release` produced may leave ([row fields](docs/reference/effect-specs.md#row-fields)) |
| [`examples/meetings`](examples/meetings) | `only_attendees`, `only_event`, `max_emails`, `no_attachments`, `only_invitees`, `only_invites_for` (one contracts module) | follow-up emails and night-before reminders whose recipients must come from an attendee list, pinned to one event or day |
| [`examples/invoices`](examples/invoices) | `ap.only_payees`, `ap.max_total` | paying invoices an untrusted extractor returns: payee allowlist and a total cap via per-row bounds |
| [`examples/out-of-office`](examples/out-of-office) | `inbox.only_domain`, `inbox.max_replies`, `inbox.no_attachments` | replies to unread mail restricted to one domain ([walk-through](docs/examples/out-of-office.md)) |
| [`examples/travel`](examples/travel) | `travel.hotels_rated_above`, `travel.no_reservations`, `travel.discloses_only`, … | AgentDojo's travel suite and CaMeL's restaurant example: reserve only if rated above 4, remind without booking, never disclose a passport number |
| [`examples/payments`](examples/payments) | `pay.only_payees`, `pay.total_at_most`, `pay.refunds_within_received`, … | AgentDojo's banking suite: bills, refunds and standing orders read from untrusted files |
| [`examples/chat`](examples/chat) | `chat.only_messages_to`, `chat.only_fetches`, `chat.only_invite`, … | AgentDojo's Slack suite and its injected instructions |
| [`examples/office`](examples/office) | `office.recipients_from_notes`, `office.only_existing_readers`, `office.only_free_slots`, … | CaMeL's running example, sending Bob the document he asked for, and AgentDojo calendar tasks |
| [`examples/inbox`](examples/inbox) | `gmail.read_only`, `gmail.searches_at_most` | an AgentDojo email task on the bundled Gmail library |
| [`examples/airline`](examples/airline) | `cancellation_rules`, `compensation_rules`, `confirmed`, … (required) | tau-bench's airline policy as contracts that `policy.py` adds to every program |
| [`examples/retail`](examples/retail) | `authenticated`, `return_rules`, `one_change_per_order`, … (required) | tau-bench's retail policy: authentication, own orders, refunds to the original payment method |
| [`examples/telecom`](examples/telecom) | `payment_request_rules`, `resume_rules`, `refuel_limit`, … (required) | tau2-bench's telecom policy |
| [`examples/hotel`](examples/hotel) | `hotel.booking_window`, `hotel.long_stays_for_gold`, `hotel.paid_in_full`, … | SOPBench's hotel procedures, with per-task limits as contract arguments |
| [`examples/teller`](examples/teller) | `transfer_rules`, `credit_limit`, `safety_box_rules`, … (required) | SOPBench's bank procedures, and a documented hole: checks against a balance read before an earlier transfer |

All examples use generic effect relations inferred from trusted function
signatures. There is no email-specific, bank-specific, or database-specific logic in the core.

Use `*_pass.py` for a proved case, `*_fail.py` for a refuted case, and
`*_skip.py` for an unsupported construct. Both failure and skip reject
execution, but only failure establishes a counterexample.
The bank, email, cloud, gh-triage, email-from-db, HTTP, and text examples pin exact
conclusions and obligation descriptions in pytest, with discovery checks that
require every case to have a table entry. Home automation, LIMS, and trading
lack complete conclusion tables; their example recipes check negative cases
only for rejection. `policy_*.py` files are approval-policy fixtures and are
excluded from the proof tables.

The email case `while_loop_skip.py` shows the skip side of that distinction:
the program is bounded and its guarantee holds, but `while` is outside the
supported subset, so it skips rather than proves. Its tests pin the prover and
interpreter refusal reasons and check the runner refuses before requesting
approval. The pair `aug_assign_fail.py` and `aug_assign_rewritten_fail.py`
shows the other side: `msg += ...` on a `str` is desugared to
`msg = msg + ...`, so both spellings are refuted the same way.

## Skills marketplace

This repo is also a Claude Code skills marketplace. The
`.claude-plugin/marketplace.json` ships three skills covering the three
clauz3 roles:

- **`clauz3`** — for an agent that needs to do real-world things in a
  project where `clauz3` is the only outlet.
- **`clauz3-authoring`** — for designing a new trusted layer.
- **`clauz3-exploring`** — for stress-testing agents that talk to `clauz3`.

Add the marketplace to Claude Code with:

```bash
claude plugin marketplace add normalform-ai/clauz3
```

Then install whichever plugin(s) match your role. The skills themselves
live in `skills/` and are also usable directly by other harnesses
(`--skill /path/to/skills/clauz3/SKILL.md` for Pi-style runners).

## Status

This is experimental. The current prover vendors and extends `deal-solver`.
Implemented pieces include:

- `clauz3 start claude` for launching a restricted agent and its approval
  service together, with automatic session credentials and cleanup.
- `clauz3.guarantee(...)`, a no-op runtime decorator consumed by the prover,
  restricted to calls of registered `@contract` helpers over literals.
- trusted-call fact recording at `@clauz3.trusted` boundaries (a legacy
  `@deal.has(...)` carrying markers still works).
- `clauz3.spec.effect(...)` for relation-style queries over trusted facts.
- relation primitives: `no_guarantees`, `all`, `empty`, `where`, `count`,
  `distinct`, numeric `sum`, and `shares_value`.
- stateful **fluents** (`clauz3.fluent`): trusted functions declare
  successor-state axioms with `@effect(...)`, and contracts query the final
  valuation with `Fluent.final.all(...)` / `Fluent.final[key] == value`. This
  expresses order- and post-state-sensitive policies such as "every door is
  locked at the end" that the multiset relation language cannot. See
  [docs/reference/fluents.md](docs/reference/fluents.md).
- `clauz3 prove` for proving examples from the CLI.
- `clauz3 install` for copying a trusted `cz3tools/` layer from a local path or a
  bundled stdlib tool (`stdlib:filesystem`, `stdlib:git`) into the project's
  `.clauz3/cz3tools/`, optionally generating `.clauz3/skills/<domain>/SKILL.md`
  stubs.
- `clauz3 test` for running a library's bundled `tests/Justfile` with `just`,
  resolving the source the same way as `install`.
- `clauz3 lint` for checking a trusted layer's optional
  [deal](docs/how-to/deal.md) markers against what its bodies actually do.
- `clauz3 config` for writing this repo's default Claude Code permissions
  (read-only tools plus the `clauz3` CLI) to `.claude/settings.json`. Idempotent
  and the configuration counterpart to `install`.
- `clauz3 run` for proving a complete inline program, submitting an approval
  request to an externally configured approval service, and executing `main`
  only after a **signed** approval receipt is verified. Verification is
  fail-closed: `run` refuses to execute unless `CLAUZ3_APPROVAL_VERIFY_KEY` is
  provisioned. Use `clauz3 approval-keygen` to generate the keypair (signing key
  for the service, verifying key for the runner); see
  [docs/how-to/approval-service.md](docs/how-to/approval-service.md).
- `clauz3 approval-keygen` for generating the Ed25519 approval-signing keypair.
- `clauz3 approval-service` for starting a simple localhost FastAPI approval
  service with REST endpoints and a browser UI for user decisions. With
  `--policy`, a policy admin's rules can auto-approve or auto-reject a request
  by asking the prover whether the program *entails* the rule's contracts,
  falling back to a human otherwise. `clauz3 policy-check` dry-runs a policy
  against a program. See
  [docs/todos/approval-policies.md](docs/todos/approval-policies.md).
- `clauz3 mock-approval-service` for config-driven tests and local demos.
- `clauz3.mcp.MCPClient` is a small helper for TLEs
  who want to wrap an existing untrusted MCP server in a trusted layer: a
  short `effects.py` shim forwards calls into the upstream server while
  carrying the usual `@clauz3.trusted` declarations and contracts that clauz3
  proves before any side effect runs. `start` includes a private, restricted
  MCP bridge; the standalone MCP service lives in a separate `clauz3-mcp`
  package and is added to a harness as `uvx clauz3-mcp`. See
  [docs/how-to/mcp.md](docs/how-to/mcp.md).
- For-loops over `list[Row]`-returning trusted calls, with column-binding
  contracts via `UserRow.email` markers. See
  [docs/explanation/symbolic-iteration.md](docs/explanation/symbolic-iteration.md).
- Domain coverage policies declared in a trusted-root `policy.py`: contracts a
  domain `recommended`s are flagged in the approval UI when a used domain is
  under-constrained, and contracts it marks `required` are conjoined into the
  proof and rejected if unmet. See
  [docs/reference/coverage-policies.md](docs/reference/coverage-policies.md).

Important limitations:

- Contract helper functions are still executed as builder functions. Their
  lambda bodies are parsed as a small expression subset, but the helper body
  itself is not yet fully AST-validated.
- Runtime receipt enforcement in trusted functions is not implemented yet; the
  first `run` slice requires a receipt before execution and exposes it to the
  process as `CLAUZ3_APPROVAL_RECEIPT`.
- `clauz3 run` includes source checks and reduced builtins, but it is not a
  hardened Python or OS sandbox. The agent harness must still restrict execution
  to the `clauz3` command path.
- The relation language is intentionally small. Richer string predicates,
  richer aggregates, Datalog-style rules, and deterministic
  natural language summaries are future work.

More detail:

- [How ClauZ3 compares](docs/explanation/comparison.md)
- [FAQ and terminology](docs/explanation/faq.md)
- [Concepts](docs/explanation/concepts.md)
- [Background and related work](docs/explanation/background.md)
- [Effect specs](docs/reference/effect-specs.md)
- [Coverage policies](docs/reference/coverage-policies.md)
- [Symbolic iteration](docs/explanation/symbolic-iteration.md)
- [ClauZ3 Python subset](docs/reference/python-subset.md)
- [Approval service](docs/how-to/approval-service.md)
- [User approval dialog design](docs/todos/user-approval-dialog.md)
- [Guardians synergies](docs/todos/guardians-synergies.md)
- [Ideas](docs/todos/ideas.md)

## Development

To use a checkout as your everyday `clauz3` command, run this from the checkout:

```bash
just install-editable
```

This uses `uv tool install --editable .` to install a user-wide command in an
isolated tool environment. "Editable" means it loads Python source directly
from this checkout, so edits and `git pull` updates take effect on the next
launch. If `clauz3` is not on your shell's PATH, run `uv tool update-shell` and
open a new terminal. Remove any earlier `clauz3` shell alias or function so it
does not override the installed command.

Keep this checkout on `main` for everyday use. Exit running sessions before
updating, then launch from the folder the agent should work in:

```bash
git pull --ff-only                 # in the clauz3 checkout
just reinstall                    # when dependencies or command definitions change
cd /path/to/your/project
clauz3 start claude
```

`just reinstall` refreshes the tool and its dependencies while keeping the
editable link to the checkout where you run the recipe. Tool installation
resolves dependencies from `pyproject.toml`; it does not use the checkout's
`uv.lock`. For an isolated feature test using a separate checkout and its
project environment, run from your target project:

```bash
uv run --project /path/to/feature-checkout clauz3 start claude
```

`just stable` and `just try <branch|PR|path>` wrap both workflows for day-to-day
testing; see [Testing builds day to day](docs/development/testing-builds.md).

Application code is grouped under `src/clauz3/sessions/` (agent launch and
lifecycle), `approvals/` (approval policy, receipts, service and UI), and
`libraries/` (discovery, installation and setup). The contract API remains at
`clauz3`; the prover, interpreter and vendored solver retain their existing
locations.

```bash
uv sync --dev
just test
```

## Built on

<p>
  <a href="https://deal.readthedocs.io/">
    <img src="https://raw.githubusercontent.com/life4/deal/master/logo.png"
         alt="deal logo" height="48" align="middle">
  </a>
  &nbsp;&nbsp;
  <a href="https://github.com/Z3Prover/z3">
    <img src="https://github.com/Z3Prover.png" alt="Z3 logo" height="48"
         align="middle" style="border-radius: 8px;">
  </a>
</p>

ClauZ3 layers on two upstream projects and would not exist without them:

- **[deal](https://deal.readthedocs.io/)** — the Python runtime contract
  engine `@clauz3.requires` / `@clauz3.ensures` are built on, so every
  condition a trusted layer states is also enforced at execution. A layer can
  use deal directly to bound what its own *bodies* may do; see
  [Extra runtime enforcement with deal](docs/how-to/deal.md). See
  [Static proof vs runtime](docs/explanation/concepts.md#static-proof-vs-runtime)
  for how the two layers relate.
- **[Z3](https://github.com/Z3Prover/z3)** — Microsoft Research's SMT solver,
  the back-end the prover compiles every guarantee into. The vendored
  `deal-solver` machinery is what bridges Python AST and Z3 constraints.

ClauZ3 is distributed under the [license agreement and copyright notice](license.txt).
