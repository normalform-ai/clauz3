<p align="center">
  <img src="assets/logo-lockup.svg#only-light" alt="ClauZ3 — Static contracts for agent-authored Python" width="420">
  <img src="assets/logo-lockup-dark.svg#only-dark" alt="ClauZ3 — Static contracts for agent-authored Python" width="420">
</p>

# ClauZ3

ClauZ3 is an alternative tool framework for AI agents (Claude Code, Codex, Antigravity, Opencode, Pi) that allows precise tunable guardrails on agent behavior, balancing trust with autonomy. Autonomous agents propose programs alongside verifiable *contracts*. Programs must be proven against the contracts before they can run.

## Try it

Run `uvx clauz3 ui` and start the [mock email tutorial](quickstarts/mock-email.md): ask an agent to send a
message, review its proved guarantees, and approve a sender that does nothing.
Then try [real file work](quickstarts/real-files.md): install a library,
approve a file write, inspect the result, and count its lines.

<video src="assets/videos/tutorial.mp4" poster="assets/workspace-ui.png" controls autoplay muted loop playsinline width="100%"
       aria-label="The email approvals tutorial: the agent submits a program to send one mock email, an approval card lists its proved guarantees, the user approves, and the program runs."></video>

*The email approvals tutorial in the browser workspace. Time spent waiting for
the agent is sped up.*

Both quickstarts use the browser workspace for chat and inline approvals,
with a terminal alternative. The explanation and reference guides below
describe how the workflow works.

## Why guarantees?

Today an agent that wants to act in the world either asks you to click
"Allow" on every tool call, or gets a blanket grant like "may use email".
ClauZ3 asks once, and asks a better question:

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

New here? [How ClauZ3 compares](explanation/comparison.md) sets it against
permission prompts, sandboxes, guardrails, and runtime policy monitors on one
page.

## Example: book a tennis court

The user asks: *"Book me a court on Saturday morning, $30 max, and tell Pat."*

<p align="center">
  <img src="assets/figure-tennis.svg" alt="UML sequence diagram of a ClauZ3 run for the tennis booking. The user asks the agent to book a Saturday-morning court for at most $30 and tell Pat. The agent submits a short program with four guarantees; ClauZ3 proves them for any list of free slots. The approval card shows only the four guarantees; the user approves and ClauZ3 verifies the signed receipt. The Python interpreter then runs the program, calling the court booking service to list Saturday's free slots and book one, and the email API to send one email. The result returns to the agent and the user." width="900">
</p>

**1. The agent writes a short program.** It asks the club for Saturday
morning's free slots, one row per court and hour with its price, books the
first slot that costs at most $30, emails Pat, and stops. It attaches four
guarantees about the program's side effects:

{{ include_file("examples/tennis/cases/weekly_booking_pass.py") }}

**2. You approve the guarantees, not the code.** The prover checks the
guarantees against *every* list of free slots the club could return, before
anything runs. The approval card shows only these four lines, each with the
sentence its contract's author wrote ("Guarantee at most n courts are
booked."):

{{ include_lines("examples/tennis/cases/weekly_booking_pass.py", "@clauz3.guarantee(") }}

- at most one booking;
- no booked slot costs more than $30;
- every booking is on Saturday;
- every email goes to Pat.

The program is there to inspect, but you don't need to read its loop to know
what it can do.

**3. The approved program runs.** ClauZ3's Python interpreter runs the
approved program. The program reaches the outside world only through the
trusted effects it imports: `free_slots` and `book` call the club's
booking service, and `email` calls the email API. (In the repo these effects
are mocks that stand in for the live services.) The run books one court,
emails Pat, and stops. A different program, or weaker guarantees, needs a new
approval.

??? note "The trusted layer behind these guarantees"

    The effects don't restrict the agent: it may list any day's free slots,
    book any slot on any day, and email anyone. The contracts decide which
    programs are acceptable. The proof relies on one promise from the layer:
    `free_slots` returns at most 10 slots. A `Slot` is also sealed, so only
    the club's service can make one: a different program that invents a
    cheaper slot is refused before proving. The loop reads one row of a single
    query per iteration, which is the shape the paper's soundness theorem
    covers. The module docstring mentions
    rerunning the approved program from cron. That is a deployment choice, and
    each run is still bounded by the same four guarantees.

    {{ include_file("examples/tennis/cz3tools/tennis/trusted/schemas.py") | indent(4) }}

    {{ include_file("examples/tennis/cz3tools/tennis/trusted/effects.py") | indent(4) }}

    {{ include_file("examples/tennis/cz3tools/tennis/trusted/contracts.py") | indent(4) }}

### What if the agent got it wrong?

Suppose the agent forgets the `break`, so the loop books every free slot
within budget:

{{ include_file("examples/tennis/cases/missing_break_fail.py") }}

The prover rejects it with a counterexample: a club with two free slots, both
within budget, so both are booked and `max_bookings(1)` fails.

```console
$ cd examples/tennis
$ clauz3 prove --trusted-root cz3tools/tennis/trusted cases/missing_break_fail.py
main: failed guarantee. Example: free_slots_result_0=[Slot(court='\x01', time='', price=-1), Slot(court='\x01', time='', price=-1)].
```

(Z3 picks any values that work, so the exact witness can vary. The prices are
negative here because the layer does not declare that prices are non-negative.) Nothing runs and nothing reaches
you for approval. The [other failing cases](https://github.com/normalform-ai/clauz3/tree/main/examples/tennis/cases)
drop the price check, book twice, book Sunday, or email the club's list, and
each breaks one guarantee.

## How it fits together

Projects split into two layers:

- **Trusted roots** such as `cz3tools/email/trusted/`: small audited modules
  containing side-effecting functions and reusable domain contracts. The prover
  trusts their signatures, `@clauz3.trusted` effect declarations,
  `@clauz3.requires(...)` preconditions, and `@contract` helper definitions.
- **Agent-authored code**: ordinary Python that imports trusted functions and
  adds `@clauz3.guarantee(...)` decorators to the function being proved.

Trusted calls bottom out into symbolic effect facts that domain contracts can
query as relations.

## Where to go next

- [How ClauZ3 compares](explanation/comparison.md) — one-page comparison with
  permission prompts, sandboxes, guardrails, and policy monitors.
- [Background and related work](explanation/background.md) — the long-form
  comparison with proof-carrying code, CaMeL, FORGE, Guardians, Dogwood,
  and neuro-formal verification.
- [Effect specs](reference/effect-specs.md) — the relation algebra over
  trusted-call facts and its current primitives.
- [Coverage policies](reference/coverage-policies.md) — how a trusted layer
  flags or enforces the guarantees an agent should make about a domain it
  uses.
- [ClauZ3 Python subset](reference/python-subset.md) — supported language
  for both agent code and contract lambdas.
- [Approval service](how-to/approval-service.md) — user-controlled approval
  boundary, startup, URL discovery, command-line arguments, and REST/UI
  routes.
- [Integration testing](how-to/integration-testing.md) — black-box recipe
  for `clauz3 run` against a localhost approval service.

For the full README with worked examples and the current status of the
prover, see the
[project README on GitHub](https://github.com/normalform-ai/clauz3#readme).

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
  [Extra runtime enforcement with deal](how-to/deal.md).
- **[Z3](https://github.com/Z3Prover/z3)** — Microsoft Research's SMT solver,
  the back-end the prover compiles every guarantee into. The vendored
  `deal-solver` machinery is what bridges Python AST and Z3 constraints.
