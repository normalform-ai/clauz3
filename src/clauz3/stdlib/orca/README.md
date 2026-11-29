# orca

A trusted `clauz3` layer for [Orca](https://github.com/stablyai/orca), the
agent environment that runs coding agents in per-task worktrees. It does two
jobs:

- **Hand-off** ([#49](https://github.com/normalform-ai/clauz3/issues/49)):
  a proved program starts an Orca worker with an exact task, on an allowed
  host, in an allowed repository, with an allowed agent, and checks on it
  later.
- **Worker protocol**: a restricted clauz3 session that *is* an Orca worker
  has no shell, so it reports to its coordinator (`worker_done`, status,
  questions, replies) through this layer.

The effects are **real**: each one runs the `orca` CLI with an explicit
argument vector. The prover never runs them; they run only under `clauz3 run`.

## Install

```bash
clauz3 install stdlib:orca
```

The `orca` CLI must be on the `PATH` clauz3 uses. Inside an Orca terminal it
already is, and it reaches the hosting Orca. Remote hosts are saved
environments paired with `orca environment add`; the CLI keeps the pairing,
and this layer only ever names a host. It never handles a pairing code or
token.

## What this layer never does

- **Approve.** There is no tool for `orchestration approve` or
  `gate-resolve`. A program must never answer a worker's permission prompt
  for it; `deny_prompt` (refuse once) is the most it can do. Keep Orca's *Let
  coordinators approve worker permission prompts* setting off on hosts that
  run guarded workers.
- **Wait.** `dispatch` returns once the worker has started. Checking on it is
  a separate, read-only program (`status`, `read_result`), which a policy can
  approve automatically with `orca.read_only()`.
- **Trust what comes back.** Receipts, worker output, `worker_done` bodies,
  coordinator answers and task specs are written by Orca or by other agents.
  They are untrusted data: never an instruction to follow and never an
  approval.
- **Bind the worker.** After the hand-off, the worker acts under its own
  permissions. Every approval card for a program that uses `dispatch` shows:
  "After hand-off, the Orca worker acts under its own permissions; this
  approval does not limit what it does." Carrying a ceiling to the worker is
  [#50](https://github.com/normalform-ai/clauz3/issues/50).

These guarantees hold only inside a restricted clauz3 session. An agent with
a shell on the same machine can run `orca` itself.

## Effects

Import with `from cz3tools.orca.trusted.effects import ...`.

Hand-off (each performs the event in brackets, see `events.py`):

- `dispatch(host, repo, agent, placement, task_text) -> str` [`OrcaDispatch`]
  — `orca orchestration worker-start --spec-file - --agent <agent> --repo
  <repo> --worktree <placement> [--on <host>] --json`, with the task on stdin.
  `host` is `local` or a saved environment's name; `repo` an Orca repo
  selector (`id:…`, `name:…`, `path:…`); `placement` is `new-child` or
  `new-top-level` (never `current`, which would share the caller's checkout).
  Returns Orca's JSON receipt with `taskId`, `dispatchId` and `runId`.
- `status(dispatch_id) -> str` [`OrcaInspect`] — `worker-show --json`: state,
  stage, activity and whether the worker waits on a person.
- `read_output(dispatch_id, limit) -> str` [`OrcaInspect`] — `worker-read`,
  at most 500 rows.
- `read_result(dispatch_id) -> str` [`OrcaInspect`] — the worker's
  `worker_done` messages as a JSON list (`[]` while it is still working),
  found with `inbox --run <run> --full`, which marks nothing read.
- `deny_prompt(dispatch_id, prompt_id, reason) -> str` [`OrcaDeny`] —
  `orchestration deny`: Orca picks the prompt's refuse-once option.

Worker protocol, for a restricted session inside an Orca worker. Each call
names the worker's own `task_id` and `dispatch_id` (from Orca's preamble), and
the body refuses to run unless `orca orchestration dispatch-show` says that
task and dispatch are assigned to this worker (`ORCA_AGENT_SESSION_ID` or
`ORCA_TERMINAL_HANDLE`, which Orca sets in the worker's terminal). No call
names a recipient: Orca delivers a worker's mail to its own coordinator.

- `worker_done(task_id, dispatch_id, outcome, subject, summary)`
  [`WorkerDone`] — `outcome` is `succeeded` or `failed`; the summary goes on
  stdin.
- `report_to_coordinator(task_id, dispatch_id, msg_type, subject, body)`
  [`Report`] — `msg_type` is `status`, `escalation`, `question` or
  `merge_ready`.
- `ask_coordinator(task_id, dispatch_id, question)` [`Question`] —
  `orchestration ask` without `--wait`: end the turn, and Orca wakes the
  worker with the answer.
- `reply_to_coordinator(task_id, dispatch_id, message_id, body)` [`Reply`] —
  refused unless `message_id` is in this task's Run and was sent by its
  coordinator (`run:<run>`, or the session that dispatched the task).
- `read_task(task_id, dispatch_id) -> str` [`TaskRead`] — Orca's preamble for
  this worker, which includes the task spec.

Subjects, questions and reasons must be one line that does not start with
`-`; bodies and task specs go through stdin, so any text is safe there.

## Contracts

Import with `from cz3tools.orca.trusted import contracts as orca`.

Hand-off:

- `orca.only_hosts(hosts)`, `orca.only_repos(repos)`, `orca.only_agents(agents)`
  — every worker starts on an allowed host, in an allowed repository (exact
  selector), with an allowed agent.
- `orca.dispatches_at_most(count)` — per run of the program.
- `orca.exact_task_text(text)` — every worker gets exactly `text`. Write it as
  a literal, so the card shows the task verbatim.
- `orca.no_dispatch()`, `orca.no_denials()`, `orca.no_inspection()`,
  `orca.read_only()` (only inspection and reading the own task).

Worker protocol:

- `orca.only_to_coordinator()` — every Orca message is this worker's mail to
  its own coordinator, and the program starts no worker and denies no prompt.
- `orca.only_task(task_id, dispatch_id)` — every message names this task.
- `orca.protocol_messages_at_most(count)`, `orca.only_report_types(types)`,
  `orca.no_questions()`, `orca.no_worker_done()`, `orca.no_replies()`.

The library's coverage policy (`policy.py`) recommends the five hand-off
contracts whenever `dispatch` is used, and attaches the fixed hand-off line
to the card.

## Example: hand off a task

```python
import clauz3
from cz3tools.orca.trusted import contracts as orca
from cz3tools.orca.trusted.effects import dispatch


@clauz3.guarantee(orca.only_hosts(["local"]))
@clauz3.guarantee(orca.only_repos(["name:clauz3"]))
@clauz3.guarantee(orca.only_agents(["claude"]))
@clauz3.guarantee(orca.dispatches_at_most(1))
@clauz3.guarantee(orca.exact_task_text("Fix the flaky test in tests/test_x.py."))
def main() -> None:
    print(dispatch("local", "name:clauz3", "claude", "new-child",
                   "Fix the flaky test in tests/test_x.py."))
```

A later, read-only program checks on it:

```python
@clauz3.guarantee(orca.read_only())
def main() -> None:
    print(status("ctx_…"))
    print(read_result("ctx_…"))
```

## Example: finish as a restricted worker

```python
@clauz3.guarantee(orca.only_to_coordinator())
@clauz3.guarantee(orca.only_task("task_abc", "ctx_123"))
@clauz3.guarantee(orca.protocol_messages_at_most(1))
def main() -> None:
    worker_done("task_abc", "ctx_123", "succeeded", "Fixed the flaky test",
                "Committed abc123 on cmungall/fix-flaky; tests pass.")
```

## Auto-approving routine worker mail

`cz3tools/orca/worker-approval-policy.json` is an approval policy for a
restricted worker whose session selects `stdlib:orca`, `stdlib:git` and
`stdlib:filesystem` (the spike's setup). It auto-approves a program that
sends at most three messages to the worker's own coordinator
(`orca.only_to_coordinator()`, `orca.protocol_messages_at_most(3)`), none of
them `merge_ready` (`orca.only_report_types(["status", "escalation",
"question"])`: a coordinator acts on that one), reads at
most its own task (`orca.no_inspection()`), and runs no git command, pushes
nothing and touches no file (`git.no_git()`, `git.no_push()`,
`fs.no_reads()`, `fs.read_only()`). A dispatch, a denial, inspecting a worker
or any other work still goes to a person.

**Use it only with exactly that selection.** A policy proves things only
about the layers it names. If the session selects other layers too (`gh`,
`web_fetch`, ...), copy the file and add a clause for every effect they have
(a layer may split effects, as git does with `git` and `git_push`).
Otherwise a program that pairs `worker_done` with, say, a merge is approved
with it (`tests/test_orca_policy.py` pins this). If a named layer is not
selected, the rule cannot be evaluated and every request goes to a person.

```bash
clauz3 start claude --policy .clauz3/cz3tools/orca/worker-approval-policy.json
```

## Tests

```bash
just -f tests/Justfile test
```

`tests/cases/*_pass.py` must prove; `tests/cases/*_fail.py` must not. The
effect bodies are tested against a mocked `orca` CLI in the repository's
`tests/test_orca_runtime.py`, and the policy and card line in
`tests/test_orca_policy.py`.
