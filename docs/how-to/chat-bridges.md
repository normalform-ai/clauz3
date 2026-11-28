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
| `events` | An unbounded queue of everything the active conversation publishes: `clauz3/user`, `session/update`, `clauz3/turn_end`, `clauz3/notice`, `clauz3/state`. It follows the session across New and conversation switches. |
| `conversation()` | The active conversation: `submit(text)`, `clear_queue()`, `resume_queue()`, `state()`, `turn`, `close()`. `submit` queues the message in the conversation's mailbox (see below). |
| `start_conversation()` | Start the agent if it is not running yet. |
| `new_conversation()` | Start a fresh conversation with the browser's New guards. Raises `ValueError` with a message for the operator while a browser tab has the workspace open, an action is running, or a workspace or library operation is in progress. |
| `list_requests()` | The approval requests, as the web UI sees them. |
| `decide_request(id, decision, shown=...)` | Record a person's decision (`approved_once`, `approved_remember`, `rejected`, ...; never an automatic one). `shown` holds the request fields the operator saw. It must include `program_sha256`, which the receipt binds, and usually also has `program`, `guarantees` and `coverage`. The service checks them, and that the request is still undecided, under the lock that signs the receipt. Otherwise it raises `DecisionRefused` with a `status` of 404, 409 or 400. It may write the profile store, so call it with `asyncio.to_thread` from async code. |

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
