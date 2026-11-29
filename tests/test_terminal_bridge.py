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
from clauz3.sessions import terminal_bridge
from clauz3.sessions.bridges import BridgeHost, bridge_factories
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

    def submit(self, text: str) -> None:
        if self.busy:
            raise ValueError(
                "An action is still running; wait or stop it before sending"
            )
        self.turn += 1
        self.submitted.append(text)
        self.events.put_nowait(
            {"method": "clauz3/user", "params": {"text": text, "turn": self.turn}}
        )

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


def test_a_busy_agent_refuses_the_prompt_gracefully(harness: Harness) -> None:
    harness.conversation.busy = True

    async def script() -> None:
        harness.terminal.type("hello\n")
        await harness.until("Not sent: An action is still running")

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
    monkeypatch.setenv(
        terminal_bridge.TERMINAL_ENV, os.ttyname(harness.terminal.terminal)
    )

    class Relay:
        def isatty(self) -> bool:
            return False

        def fileno(self) -> int:
            return relay_read

    async def main() -> None:
        bridge = TerminalBridge(harness.host, Relay())
        running = asyncio.create_task(bridge.run())
        await harness.wait(lambda: "attached" in harness.terminal.screen())
        os.write(relay_write, b"hello\n")
        await harness.wait(lambda: harness.conversation.submitted)
        os.close(relay_write)  # the launcher exited
        await asyncio.wait_for(running, 5)

    asyncio.run(main())
    # The bridge ended the relay, which tells clauz3 ui to stop reading, and
    # left /dev/null on the descriptor so nothing else reuses it.
    assert os.fstat(relay_read).st_rdev == os.stat(os.devnull).st_rdev
    os.close(relay_read)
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
