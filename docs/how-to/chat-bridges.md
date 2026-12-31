# Write a chat bridge

A chat bridge lets the operator prompt a `clauz3 ui` session and decide its
approval requests from another app, such as a team chat. Bridges ship as
separate Python packages. They run inside the session server, so a bridge's
own tokens never reach the agent, and decisions never cross a new network API.

## Enable a bridge

Install the bridge's package into the same environment as `clauz3`. Then name
it in `CLAUZ3_BRIDGES` when you start the server:

```
CLAUZ3_BRIDGES=example clauz3 ui
```

`CLAUZ3_BRIDGES` takes a comma-separated list. An installed bridge that is not
named is never imported. A name with no installed bridge, or a bridge that
fails to import, is logged and skipped.

Clauz3 ships one bridge, `terminal`, which needs no installation or tokens:

```
CLAUZ3_BRIDGES=terminal clauz3 ui
```

It is described [below](#worked-example-the-terminal-bridge) as the example
to copy.

## Register one

A bridge package registers a factory under the `clauz3.bridges` entry-point
group:

```toml
[project.entry-points."clauz3.bridges"]
example = "example_bridge:create_bridge"
```

The factory receives a `clauz3.sessions.bridges.BridgeHost` and returns an
object with `async def run(self) -> None`. The server runs `run()` in the
background and cancels it at shutdown. If it raises, the error is logged,
the server keeps running, and the bridge's event queue stops being fed.

```python
from clauz3.sessions.bridges import BridgeHost


class ExampleBridge:
    def __init__(self, host: BridgeHost) -> None:
        self.host = host

    async def run(self) -> None:
        while True:
            event = await self.host.events.get()
            ...  # mirror output, post approval requests, read replies


def create_bridge(host: BridgeHost) -> ExampleBridge:
    return ExampleBridge(host)
```

## What the host offers

| Member | Use |
| --- | --- |
| `key` | The session this host serves. A bridge's factory gets the host of the browser's session, `browser`. |
| `session(key)` | The host of another session, opened if it is new. See [Sessions](#sessions). |
| `events` | An unbounded queue of everything the session's conversation publishes: `clauz3/user`, `session/update`, `clauz3/turn_end`, `clauz3/notice`, `clauz3/state`. It follows the session across New and conversation switches. |
| `conversation()` | The session's live conversation: `submit(text)`, `clear_queue()`, `resume_queue()`, `state()`, `turn`, `close()`. `submit` queues the message in the conversation's mailbox (see below). |
| `start_conversation()` | Start the agent if it is not running yet. |
| `new_conversation()` | Start a fresh conversation with the browser's New guards. Raises `ValueError` with a message for the operator while a browser tab has the workspace open (for the browser's session), the session's action is running, or a workspace or library operation is in progress. |
| `list_requests()` | The approval requests, as the web UI sees them. |
| `decide_request(id, decision, shown=...)` | Record a person's decision (`approved_once`, `approved_remember`, `rejected`, ...; never an automatic one). `shown` holds the request fields the operator saw. It must include `program_sha256`, which the receipt binds, and usually also has `program`, `guarantees` and `coverage`. The service checks them, and that the request is still undecided, under the lock that signs the receipt. Otherwise it raises `DecisionRefused` with a `status` of 404, 409 or 400. It may write the profile store, so call it with `asyncio.to_thread` from async code. |

Every member except `list_requests` and `decide_request` acts on the host's
own session. The approval requests are the server's, whichever session made
them (see [Sessions](#sessions)).

The helpers in `clauz3.approvals.descriptions` (`coverage_detail`,
`COVERAGE_LABEL`, `coverage_severity`) render coverage the way the web UI
does.

## Sending while the agent is busy

`submit(text)` never bounces because the agent is busy. It validates the text
at once, raising `ValueError` for a slash command, an empty or overlong
message, a transcript without room for it, or a full mailbox (20 messages),
and otherwise puts the message in the
conversation's mailbox. It returns a `Queued` dict with the message's `id` and
its `position`: 0 when it started as the turn at once, otherwise its 1-based
place in the queue, behind the running turn. A bridge can acknowledge from
that:

```python
queued = host.conversation().submit(text)
if queued["position"]:
    ahead = queued["position"]  # the running turn plus earlier queued messages
    await reply(f"Queued, {ahead} ahead")
```

Each queued message runs as its own turn, so its `clauz3/user` event (which
carries the same `id`) and `clauz3/turn_end` arrive later. `state()["queue"]`
lists what is waiting (`id`, `text`, `position`), and every change is
published as `clauz3/state`. `submit` still raises `ValueError` once the
conversation is stopped. Stop (`close()`) keeps the queue; call
`clear_queue()` to drop it. A restored mailbox, or one behind a turn that
failed with an agent error, is held (`state()["queueHeld"]`) until the next
`submit` or a `resume_queue()`. Approval decisions never go through the
mailbox.

## Sessions

A session server holds one conversation per *session key*. The browser's
session has the key `browser`, and the host a bridge's factory receives
serves it, so a bridge that only follows the browser needs nothing more. A
bridge that serves several threads or channels asks for a host per key:

```python
thread = self.host.session(f"slack:{team}/{channel}/{thread_ts}")
await thread.start_conversation()
queued = thread.conversation().submit(text)
```

The key is opaque to the server: the bridge chooses it, so that one thread
always reaches the same session. It may be any text of 1 to 256 characters that is not only whitespace.
`session(key)` opens a new session with a fresh conversation, but does not
start its agent; `start_conversation()` does. Until it starts, the
conversation follows the workspace's current libraries. No session opens
while the browser switches workspace (`session(key)` raises `ValueError`),
and a switch closes the sessions that have not started. No session other than
the browser's starts during a library operation, or while the browser replaces
its conversation. When a bridge stops, the sessions it opened stop too and
leave the registry, unless another bridge follows them. Asking again for the same key
returns the same host, whose `events` queue follows that session only,
across its New. `new_conversation()` on a host replaces only that host's
session's conversation; other sessions keep running. A conversation opened
for another session is saved in the workspace's conversation list like the
browser's, and the browser refuses to open one while its session holds it.

Each session has its own mailbox, with the semantics
[above](#sending-while-the-agent-is-busy), and its own run-status file.
Until sessions get their own workspaces, they share the browser's workspace,
so they take turns: a session's queued message waits while another session's
turn or program run is going, and starts once that finishes. It is queued, never refused, as
`submit` returns. While it waits, `state()["waitingFor"]` names the session it
waits for. A session's own queued messages run back to back, so a message in
another session starts once that mailbox is empty or held. A run waiting for an approval holds every other session back until
someone decides it or stops that session. Stop (`close()`) and decisions
never wait.

The server caps how many agent processes run at once, across the browser's
session and every other: `clauz3 ui --max-sessions N`, 4 by default. A
session that starts past the cap stops with an error in `state()["error"]`,
and `new_conversation()` raises `ValueError` with that message; stop another
session, then call `new_conversation()` again.

What the sessions still share, for now:

- **The library selection.** The approval service authorizes one set of
  libraries, set by the browser's conversation. A new conversation in
  another session takes that set. While another session's agent runs, the
  browser refuses to switch workspace, apply library changes, or start or
  select a conversation with other libraries or other files of them. Should
  such a change slip past those checks, the browser's conversation stops with
  an error rather than start with libraries the service does not authorize.
  If the browser's conversation pauses
  automatic approvals after its libraries changed, the pause applies to every
  session.
- **Approval requests.** `list_requests()` lists every request in the
  server, and a request does not yet name the session that made it. Because
  sessions take turns, the requests still awaiting a decision come from the
  session that is running, apart from those of a session that was stopped
  while its request waited.

## Responsibilities

A bridge acts with the operator's authority, so it must:

- act only for the operator, and fail closed when it cannot tell who sent a
  message;
- show the operator what the web UI shows before a decision: guarantees,
  program and coverage gaps. Pass those fields as `shown`, and never approve
  a request it could not show in full;
- keep its tokens out of anything it posts, and never post the web UI
  sign-in link, which carries the approver key;
- mirror only the turns it started, not ones started in the browser.

## Worked example: the terminal bridge

`clauz3.sessions.terminal_bridge` lets the person at the terminal that ran
`clauz3 ui` chat with the agent and decide approval requests there, alongside
the browser. It is small on purpose: copy it when you write a bridge for
another chat app. A session looks like this:

```
$ CLAUZ3_BRIDGES=terminal clauz3 ui --tutorial
Terminal bridge attached. Type a prompt, or /help.
...
Clauz3 workspace ready. Press Ctrl-C to stop.
Using the email tools, send a one-line hello email to alice@example.com.
[tool] mcp__clauz3__tools
[tool] mcp__clauz3__run
== Approval request clr_a4315421a634 (main) ==
Guarantees:
  - rules.only(['alice@example.com'])
    Every simulated email targets one of ["alice@example.com"].
    Resolved contract: tools.email.trusted.contracts.only (Mock email, mock)
  - rules.at_most(1)
    At most 1 simulated emails may be sent.
    Resolved contract: tools.email.trusted.contracts.at_most (Mock email, mock)
Warnings:
  ! Includes simulated tools: tools/email/trusted/effects.py:send_email
Program:
  | import clauz3
  | from cz3tools.email.trusted.effects import send_email
  | from cz3tools.email.trusted import contracts as rules
  |
  | @clauz3.guarantee(rules.only(["alice@example.com"]))
  | @clauz3.guarantee(rules.at_most(1))
  | def main():
  |     send_email("alice@example.com", "Hello Alice!")
Decide with /approve clr_a4315421a634 or /reject clr_a4315421a634
/approve clr_a4315421a634
Approved clr_a4315421a634.
> I sent "Hello Alice!" to alice@example.com, but nothing was actually delivered.
...
```

Plain lines are prompts. Lines that start with `/` are the bridge's commands.
The server refuses the agent's own slash commands, so `/` cannot collide with
them:

| Command | Effect |
| --- | --- |
| `/status` | Workspace, agent, busy or idle, libraries and pending requests. |
| `/requests` | Print every pending approval request again, in full. |
| `/approve <id>` | Approve a printed request once. |
| `/reject <id>` | Reject a printed request. |
| `/new` | Start a new conversation, with the browser's New guards. |
| `/stop` | Stop the current conversation. |
| `/quit` | Detach the terminal (Ctrl-D does the same). The server keeps running. |
| `/help` | List the commands. |

The bridge runs only when its stdin is a terminal. A piped or daemonised
server logs `Terminal bridge not started` and carries on without it, so
whatever is on a non-interactive stdin can never prompt the agent or approve a
program.

Under `clauz3 ui` the session server never reads the terminal itself.
`clauz3 ui` normally gives the server no stdin. When `CLAUZ3_BRIDGES` names
`terminal` and `clauz3 ui` is the foreground job of an interactive terminal,
`clauz3 ui` reads the terminal and relays each line to the server over a pipe,
and names the terminal in `CLAUZ3_TERMINAL` so the bridge can write to it.
Otherwise it prints `The terminal bridge is off` and the server gets no
input. The relay reads nothing until the bridge reports that it listens (it
writes a byte to the descriptor named in `CLAUZ3_TERMINAL_ATTACHED`), and it
stops as soon as the bridge closes that descriptor, so a line typed after
`/quit` stays with the shell. If the bridge never attaches, for example
because the installed clauz3 lacks it, `clauz3 ui` prints `The terminal
bridge did not start` and leaves the terminal alone. Because the shell's job control governs the reader, Ctrl-Z (also
under `uv run`) or `bg` stops the relay and the shell gets its input back;
`fg` resumes it. When `clauz3 ui` exits, the server's input ends and the
bridge detaches. The server's own logs still go to its private log file.

### Walk-through

The source is one module,
[`src/clauz3/sessions/terminal_bridge.py`](https://github.com/normalform-ai/clauz3/blob/main/src/clauz3/sessions/terminal_bridge.py).
Read it from the bottom up.

**Registration.** `create_bridge` is the factory. Clauz3's own
`pyproject.toml` registers it the same way a separate package would, so the
bridge loads through the same path as every third-party bridge:

```toml
[project.entry-points."clauz3.bridges"]
terminal = "clauz3.sessions.terminal_bridge:create_bridge"
```

**Identity.** `TerminalBridge.run` decides who it acts for before doing
anything else. A chat bridge must check each message's sender against the
configured operator (a Slack bridge, for example, compares Slack user IDs). Here the only
sender is whoever types at the terminal, so the check is that there is an
interactive terminal at all: `operator_terminal` returns stdin's terminal, or
the one `clauz3 ui` relays. If there is none, `run` logs and returns, which
stops the bridge without affecting the server.

**Reading input.** `read_lines` asks the event loop to watch the terminal's
file descriptor (`loop.add_reader`) and reads only when a line is ready. It
never blocks the server's loop, and it leaves no thread stuck in `readline`
when the bridge detaches or the server shuts down. Input ends at end of file
(Ctrl-D, or `clauz3 ui` exiting and closing the relay) or when the terminal
hangs up (`read_input` turns the hangup's `EIO` into end of input).
`read_commands` consumes the lines inside `contextlib.aclosing`, so `/quit`
releases the descriptor at once. A chat bridge reads its service's socket or
webhook here instead.

**Supervision.** `attach` runs three tasks: reading commands, following
events and watching requests. When any of them ends, it cancels the others.
Input ending detaches the bridge; an exception is printed and re-raised, so
the server logs it and the bridge never looks attached while cards have
stopped appearing.

**Commands and prompts.** `parse_command` separates commands from prompts,
and `handle_line` dispatches them. `prompt` starts the agent if needed and
calls `conversation().submit(text)`, which puts the prompt in the
conversation's mailbox. When a turn is already running, the bridge prints the
prompt's queue position; it runs as a turn of its own later. Submit raises
`ValueError` only for text that can never run (an agent slash command, or one
past the history limit) or once the conversation has stopped; the bridge
prints the reason rather than failing. It records the message `id` that
`submit` returns.

**Mirroring.** `follow_events` reads `host.events`, the stream the browser
also gets. A `clauz3/user` event carrying one of the recorded ids (when that
message starts, which may be some turns later) turns mirroring on; any other
turn, such as one typed in the browser, turns
it off. While mirroring, `agent_message_chunk` updates are streamed as plain
text by `print_agent`, which starts every line with `> `. Only the bridge
writes at the start of a line, so the agent cannot print something that
passes for an approval card or `Approved clr_….`. Tool calls print one line, notices and errors print, and
`clauz3/turn_end` ends the reply. A browser turn's output never reaches the
terminal.

**Approval cards.** `watch_requests` polls `list_requests()` once a second
(off the event loop, because it takes the approval service's lock) and
`print_requests` prints each new pending request with `render_request`. The
card has what the web UI shows before a decision: the guarantees with their
descriptions, the contract each resolved to and any `value_warnings` about
values that are easy to misread; the fixed notices of the
domains the program uses, under `Beyond this approval` (for example that an
agent the program hands work to acts under its own permissions; the
heading is marked `stated by the request, not verified` when the service
verified nothing, and an unverifiable request shows the same warning the web
UI shows, from `notice_lines` in `clauz3.approvals.descriptions`); under
`Warnings`, coverage gaps worst first (using
`coverage_detail`, `COVERAGE_LABEL` and `coverage_severity` from
`clauz3.approvals.descriptions`), simulated tools, source inspection errors,
paused automatic approvals and profile errors; and the whole program. If a printed request's fields
change, its card is printed again. Listing and deciding take turns under one
lock, so a request decided here is never printed again from a listing taken
just before the decision.
Every value from the agent or a program goes through `plain`, which escapes
newlines and every other control or format character, so no value can start
a line of its own, hide a line or redraw the screen. Multi-line text (the
program and the agent's reply) is split into lines first, and each line is
marked: `  | ` for the program, `> ` for the agent.

**Decisions.** `decide` acts only on a request whose card this terminal
printed, and only when the operator names it: `/approve <id>`. It passes the
printed card's fields as `shown`: `bound` picks every field in `SHOWN_FIELDS`,
which lists each one the card prints, including `program_sha256`. The service compares them with the
request under the lock that signs the receipt. `decide_request` runs through
`asyncio.to_thread` because it may write the profile store. A refusal is a
`DecisionRefused`, printed with its status: 404 for an unknown request, 409
when it was already decided (for example in the browser) or changed after it
was printed, 400 for a decision the service does not allow. After a 404 or
409 the stale card is forgotten, and a changed request is printed afresh.

**What it leaves to the web UI.** The terminal offers only one-off decisions.
Approve and remember (Always Allow) stays in the web UI, which also shows each
contract's source and documentation, and lets the operator
manage the remembered decision afterwards. A remembered decision applies to
future requests too, so it should be made where all of that is visible. The
bridge never prints the approver sign-in link or any token; `/status` leaves
out the state's browser URL.

### Full source

??? example "src/clauz3/sessions/terminal_bridge.py"

    ```python
    --8<-- "src/clauz3/sessions/terminal_bridge.py"
    ```

### Tests

`tests/test_terminal_bridge.py` drives the bridge with a fake `BridgeHost` and
a pseudo-terminal: prompting, mirroring only the bridge's own turns, marked
agent text, a busy agent, an approval round trip, a 409 when the browser
decided first, a changed request, the non-terminal refusal, `/quit`, Ctrl-D, a
hangup, the relayed terminal and a failing watcher. `tests/test_bridges.py`
loads it from its entry point inside the real session server, and
`tests/test_start.py` checks the launcher's relay. Use the same
fakes for your own bridge.
