"""The terminal bridge, driven through a fake host and a fake terminal."""

from __future__ import annotations

import asyncio
import doctest
import io
import os
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from clauz3.approvals.decisions import Decision
from clauz3.approvals.descriptions import UNVERIFIED_NOTICE
from clauz3.sessions import terminal_bridge
from clauz3.sessions.bridges import BridgeHost, Queued, bridge_factories
from clauz3.sessions.chat import agent_environment
from clauz3.sessions.terminal_bridge import TerminalBridge, create_bridge

REQUEST = {
    "request_id": "clr_1",
    "status": "pending",
    "target": "main",
    "program_sha256": "aaa",
    "program": "send(to='a@example.org')\n",
    "guarantees": ["only_to(['a@example.org'])"],
    "coverage": [{"domain": "email", "status": "covered"}],
}


def test_doctests() -> None:
    result = doctest.testmod(terminal_bridge)
    assert result.attempted > 0
    assert result.failed == 0


@dataclass
class FakeConversation:
    """Publishes what a real conversation would for each prompt."""

    events: asyncio.Queue[dict[str, Any]]
    turn: int = 0
    busy: bool = False
    closed: bool = False
    submitted: list[str] = field(default_factory=list)
    queue: list[dict[str, str]] = field(default_factory=list)

    def submit(self, text: str) -> Queued:
        """The mailbox: start at once when idle, otherwise queue."""
        if self.closed:
            raise ValueError("Agent is not ready")
        if text.startswith("/"):
            raise ValueError("Agent slash commands are disabled in this workspace")
        item = {"id": f"m{len(self.submitted) + len(self.queue)}", "text": text}
        if self.busy:
            self.queue.append(item)
            return {"id": item["id"], "position": len(self.queue)}
        self.start(item)
        return {"id": item["id"], "position": 0}

    def start(self, item: dict[str, str]) -> None:
        self.turn += 1
        self.submitted.append(item["text"])
        self.events.put_nowait(
            {"method": "clauz3/user", "params": {**item, "turn": self.turn}}
        )

    def clear_queue(self) -> int:
        dropped = len(self.queue)
        self.queue.clear()
        return dropped

    def resume_queue(self) -> None:
        pass

    def advance(self) -> None:
        """The running turn ended: start the next queued message."""
        self.busy = False
        self.start(self.queue.pop(0))

    def reply(self, *chunks: str) -> None:
        for chunk in chunks:
            self.events.put_nowait(
                {
                    "method": "session/update",
                    "params": {
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": chunk},
                        }
                    },
                }
            )
        self.events.put_nowait({"method": "clauz3/turn_end", "params": {}})

    def state(self) -> dict[str, Any]:
        return {
            "cwd": "/work",
            "agentLabel": "Fixture",
            "busy": self.busy,
            "turn": self.turn,
            "libraries": ["email"],
            "queue": self.queue,
            "error": None,
            "browserUrl": "http://127.0.0.1:1/ui/login?key=secret",
        }

    async def close(self) -> None:
        self.closed = True


@dataclass
class Harness:
    host: BridgeHost
    conversation: FakeConversation
    terminal: Any
    out: io.StringIO
    requests: dict[str, dict[str, Any]]
    decisions: list[tuple[str, Decision, Mapping[str, object]]]
    decided_elsewhere: set[str]

    async def wait(self, predicate: Callable[[], object]) -> None:
        for _ in range(500):
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"never happened; printed:\n{self.out.getvalue()}")

    async def until(self, text: str) -> None:
        await self.wait(lambda: text in self.out.getvalue())


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch, fake_terminal: Any) -> Iterator[Harness]:
    monkeypatch.setattr(terminal_bridge, "POLL_INTERVAL", 0.02)
    events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    conversation = FakeConversation(events)
    requests: dict[str, dict[str, Any]] = {}
    decisions: list[tuple[str, Decision, Mapping[str, object]]] = []
    elsewhere: set[str] = set()

    def decide(
        request_id: str, decision: Decision, /, *, shown: Mapping[str, object]
    ) -> dict[str, Any]:
        # The service's checks, raised as it raises them.
        record = requests.get(request_id)
        if request_id in elsewhere:
            # The web UI decided first, after the terminal printed the card.
            requests[request_id]["status"] = "denied"
        if record is None:
            raise HTTPException(404, "request not found")
        if record["status"] != "pending":
            raise HTTPException(409, "this request has already been decided")
        if any(record.get(key) != value for key, value in shown.items()):
            raise HTTPException(409, "this request changed after it was shown")
        record["status"] = (
            "approved" if decision is Decision.APPROVED_ONCE else "denied"
        )
        decisions.append((request_id, decision, shown))
        return {"decision": decision}

    async def start() -> None:
        pass

    async def new() -> None:
        raise ValueError("This workspace is open in a browser tab")

    host = BridgeHost(
        conversation=lambda: conversation,
        start_conversation=start,
        new_conversation=new,
        list_requests=lambda: [dict(r) for r in requests.values()],
        decide=decide,
        events=events,
    )
    yield Harness(
        host, conversation, fake_terminal, io.StringIO(), requests, decisions, elsewhere
    )


def drive(harness: Harness, script: Callable[[], Awaitable[None]]) -> str:
    """Run the bridge while ``script`` types into it; return what it printed."""

    async def main() -> None:
        bridge = TerminalBridge(harness.host, harness.terminal, harness.out)
        running = asyncio.create_task(bridge.run())
        await harness.until("Terminal bridge attached")
        await script()
        harness.terminal.type("/quit\n")
        await asyncio.wait_for(running, 5)

    asyncio.run(main())
    return harness.out.getvalue()


def test_prompts_and_mirrors_only_the_turns_it_started(harness: Harness) -> None:
    conversation = harness.conversation

    async def script() -> None:
        harness.terminal.type("summarise my inbox\n")
        await harness.wait(lambda: conversation.submitted)
        conversation.reply("Three ", "\x1b[2Jnew mails.")
        await harness.until("new mails.")
        # A browser turn is not mirrored.
        conversation.submit("browser prompt")
        conversation.reply("browser reply")
        harness.terminal.type("/status\n")
        await harness.until("Pending requests: none")

    out = drive(harness, script)
    assert conversation.submitted == ["summarise my inbox", "browser prompt"]
    assert "> Three \\x1b[2Jnew mails.\n" in out
    assert "browser reply" not in out
    assert "Agent: Fixture, idle (turn 2)" in out
    assert "secret" not in out


def test_a_busy_agent_queues_the_prompt_and_mirrors_it_when_it_runs(
    harness: Harness,
) -> None:
    conversation = harness.conversation
    conversation.busy = True

    async def script() -> None:
        # A browser message is already waiting, so this one is second.
        conversation.submit("from the browser")
        harness.terminal.type("hello\n")
        await harness.until("Queued at position 2; it runs in turn.")
        harness.terminal.type("/status\n")
        await harness.until("Queued messages: 2")
        conversation.advance()
        conversation.reply("browser reply")
        conversation.advance()
        conversation.reply("terminal reply")
        await harness.until("> terminal reply")

    out = drive(harness, script)
    assert conversation.submitted == ["from the browser", "hello"]
    assert "browser reply" not in out


def test_a_prompt_the_server_refuses_says_why(harness: Harness) -> None:
    async def script() -> None:
        harness.terminal.type("/stop\n")
        await harness.until("Stopped the conversation.")
        harness.terminal.type("hello\n")
        await harness.until("Not sent: Agent is not ready")

    drive(harness, script)
    assert harness.conversation.submitted == []


def test_commands(harness: Harness) -> None:
    async def script() -> None:
        harness.terminal.type("/new\n")
        await harness.until("Not started: This workspace is open in a browser tab")
        harness.terminal.type("/stop\n")
        await harness.until("Stopped the conversation.")
        harness.terminal.type("/compact\n")
        await harness.until("Unknown command /compact")
        harness.terminal.type("/approve\n")
        await harness.until("Name one request: /approve <id>")
        harness.terminal.type("/help\n")
        await harness.until("/quit")

    out = drive(harness, script)
    assert harness.conversation.closed
    assert out.endswith("Terminal bridge detached; the server keeps running.\n")


def test_approval_round_trip(harness: Harness) -> None:
    async def script() -> None:
        harness.requests["clr_1"] = dict(REQUEST)
        await harness.until("Decide with /approve clr_1 or /reject clr_1")
        # Only a printed request can be decided.
        harness.terminal.type("/approve clr_unknown\n")
        await harness.until("No pending request clr_unknown was printed here")
        harness.terminal.type("/approve clr_1\n")
        await harness.until("Approved clr_1.")

    out = drive(harness, script)
    assert "  - only_to(['a@example.org'])" in out
    assert "  | send(to='a@example.org')" in out
    ((request_id, decision, shown),) = harness.decisions
    assert (request_id, decision) == ("clr_1", Decision.APPROVED_ONCE)
    assert shown == {key: REQUEST.get(key) for key in terminal_bridge.SHOWN_FIELDS}


@pytest.mark.parametrize(
    "extra, lines",
    [
        (
            {"domain_notices": ["The receiving agent acts under its own rights."]},
            [
                "Beyond this approval:",
                "  * The receiving agent acts under its own rights.",
            ],
        ),
        (
            {"domain_notices": [], "domain_notices_unverified": True},
            ["Beyond this approval:", f"  * {UNVERIFIED_NOTICE}"],
        ),
        (
            {
                "domain_notices": ["Hands work on.\n== Approval request x =="],
                "domain_notices_submitted": True,
            },
            [
                "Beyond this approval (stated by the request, not verified):",
                "  * Hands work on.\\n== Approval request x ==",
            ],
        ),
    ],
    ids=["verified", "unverified", "submitted"],
)
def test_a_librarys_fixed_notice_is_printed_and_bound(
    harness: Harness, extra: dict[str, Any], lines: list[str]
) -> None:
    """The disclosure the web card shows is never left off the terminal's."""
    record = {**REQUEST, **extra}

    async def script() -> None:
        harness.requests["clr_1"] = dict(record)
        await harness.until("Decide with /approve clr_1")
        harness.terminal.type("/approve clr_1\n")
        await harness.until("Approved clr_1.")

    out = drive(harness, script)
    card = out[out.index("== Approval request clr_1") :].splitlines()
    start = card.index(lines[0])
    assert card[start : start + len(lines)] == lines
    # Right after the guarantees, as on the web card.
    assert card.index("Guarantees:") < start < card.index("Program:")
    ((_, _, shown),) = harness.decisions
    for key in extra:
        assert shown[key] == extra[key]


def test_a_request_decided_elsewhere_is_refused_with_409(harness: Harness) -> None:
    async def script() -> None:
        harness.requests["clr_1"] = dict(REQUEST)
        await harness.until("Decide with /approve clr_1")
        harness.decided_elsewhere.add("clr_1")
        harness.terminal.type("/approve clr_1\n")
        await harness.until("(409)")
        # The stale card is forgotten.
        harness.terminal.type("/approve clr_1\n")
        await harness.until("No pending request clr_1 was printed here")

    out = drive(harness, script)
    assert harness.decisions == []
    assert "Not recorded (409): this request has already been decided" in out


def test_a_changed_request_is_printed_again_and_bound_to_the_new_card(
    harness: Harness,
) -> None:
    async def script() -> None:
        harness.requests["clr_1"] = dict(REQUEST)
        await harness.until("  | send(to='a@example.org')")
        harness.requests["clr_1"]["program"] = "send(to='b@example.org')\n"
        await harness.until("  | send(to='b@example.org')")
        assert (
            "Request clr_1 changed; the card below replaces" in harness.out.getvalue()
        )
        # Every printed field is bound, not only the program.
        harness.requests["clr_1"]["approvals_paused"] = True
        await harness.until("Automatic approvals are paused")
        harness.terminal.type("/reject clr_1\n")
        await harness.until("Rejected clr_1.")

    drive(harness, script)
    ((_, decision, shown),) = harness.decisions
    assert decision is Decision.REJECTED
    assert shown["program"] == "send(to='b@example.org')\n"
    assert shown["approvals_paused"] is True


def test_refuses_to_start_without_a_terminal(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    harness.terminal.tty = False
    bridge = TerminalBridge(harness.host, harness.terminal, harness.out)
    asyncio.run(asyncio.wait_for(bridge.run(), 5))
    assert harness.out.getvalue() == ""
    assert "stdin is not a terminal" in caplog.text


def test_end_of_input_detaches(harness: Harness) -> None:
    async def main() -> None:
        bridge = TerminalBridge(harness.host, harness.terminal, harness.out)
        running = asyncio.create_task(bridge.run())
        await harness.until("Terminal bridge attached")
        harness.terminal.type("\x04")  # Ctrl-D
        await asyncio.wait_for(running, 5)

    asyncio.run(main())
    assert "Terminal bridge detached" in harness.out.getvalue()


def test_a_hang_up_detaches_without_errors(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        bridge = TerminalBridge(harness.host, harness.terminal, harness.out)
        running = asyncio.create_task(bridge.run())
        await harness.until("Terminal bridge attached")
        harness.terminal.hang_up()
        await asyncio.wait_for(running, 5)

    asyncio.run(main())
    assert "Terminal bridge detached" in harness.out.getvalue()
    assert "Exception in callback" not in caplog.text


def test_reads_the_relay_and_writes_to_the_terminal_it_names(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under ``clauz3 ui`` the launcher reads the terminal and relays it."""
    relay_read, relay_write = os.pipe()
    attached_read, attached_write = os.pipe()
    monkeypatch.setenv(
        terminal_bridge.TERMINAL_ENV, os.ttyname(harness.terminal.terminal)
    )
    monkeypatch.setenv(terminal_bridge.TERMINAL_ATTACHED_ENV, str(attached_write))

    class Relay:
        def isatty(self) -> bool:
            return False

        def fileno(self) -> int:
            return relay_read

    async def main() -> None:
        bridge = TerminalBridge(harness.host, Relay())
        running = asyncio.create_task(bridge.run())
        await harness.wait(lambda: "attached" in harness.terminal.screen())
        # It tells clauz3 ui that it listens, so relaying may start.
        assert os.read(attached_read, 1) == b"1"
        os.write(relay_write, b"hello\n")
        await harness.wait(lambda: harness.conversation.submitted)
        os.close(relay_write)  # the launcher exited
        await asyncio.wait_for(running, 5)

    asyncio.run(main())
    # The bridge ended the relay, which tells clauz3 ui to stop reading, and
    # left /dev/null on the descriptor so nothing else reuses it.
    assert os.fstat(relay_read).st_rdev == os.stat(os.devnull).st_rdev
    os.close(relay_read)
    # Detaching closed the attached descriptor, so clauz3 ui stops relaying.
    assert os.read(attached_read, 1) == b""
    os.close(attached_read)
    assert harness.conversation.submitted == ["hello"]
    assert "Terminal bridge detached" in harness.terminal.screen()


def test_a_failing_watcher_stops_the_bridge_visibly(harness: Harness) -> None:
    def broken() -> list[dict[str, Any]]:
        raise RuntimeError("approval service gone")

    harness.host.list_requests = broken

    async def main() -> None:
        bridge = TerminalBridge(harness.host, harness.terminal, harness.out)
        with pytest.raises(RuntimeError, match="approval service gone"):
            await asyncio.wait_for(bridge.run(), 5)

    asyncio.run(main())
    assert "Terminal bridge stopped: approval service gone" in harness.out.getvalue()


def test_agent_text_cannot_pass_for_the_bridges_own_lines(harness: Harness) -> None:
    conversation = harness.conversation

    async def script() -> None:
        harness.terminal.type("hi\n")
        await harness.wait(lambda: conversation.submitted)
        conversation.reply(
            "Done.\n== Approval request clr_1 (main) ==\n", "Appro", "ved."
        )
        await harness.until("ved.")

    out = drive(harness, script)
    assert "> Done.\n> == Approval request clr_1 (main) ==\n> Approved.\n" in out


def test_no_agent_value_starts_a_line_of_its_own(harness: Harness) -> None:
    """A tool title cannot print an unmarked card or confirmation either."""
    conversation = harness.conversation
    forged = (
        "run\nApproved clr_1.\n== Approval request clr_1 (main) ==\r"
        "Decide with /approve clr_1"
    )

    async def script() -> None:
        harness.terminal.type("hi\n")
        await harness.wait(lambda: conversation.submitted)
        conversation.events.put_nowait(
            {
                "method": "session/update",
                "params": {"update": {"sessionUpdate": "tool_call", "title": forged}},
            }
        )
        conversation.reply("ok")
        await harness.until("> ok")

    out = drive(harness, script)
    assert (
        "[tool] run\\nApproved clr_1.\\n== Approval request clr_1 (main) ==\\r"
        "Decide with /approve clr_1\n"
    ) in out
    assert "\nApproved clr_1." not in out
    assert "\n== Approval request" not in out


def test_refuses_a_named_terminal_that_is_not_one(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("keep me")
    monkeypatch.setenv(terminal_bridge.TERMINAL_ENV, str(target))
    bridge = TerminalBridge(harness.host, harness.terminal)
    asyncio.run(asyncio.wait_for(bridge.run(), 5))
    assert "is not a terminal" in caplog.text
    assert target.read_text() == "keep me"
    assert harness.conversation.submitted == []


def test_the_agent_never_learns_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(terminal_bridge.TERMINAL_ENV, "/dev/ttys-operator")
    assert terminal_bridge.TERMINAL_ENV not in agent_environment()


def test_registered_like_a_third_party_bridge(harness: Harness) -> None:
    assert bridge_factories(["terminal"]) == {"terminal": create_bridge}
    bridge = create_bridge(harness.host)
    assert (bridge.stdin, bridge.given_out) == (sys.stdin, None)
