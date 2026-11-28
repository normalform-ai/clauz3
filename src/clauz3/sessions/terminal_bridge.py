"""The terminal bridge: chat with the agent from the session server's terminal.

``CLAUZ3_BRIDGES=terminal clauz3 ui`` lets the person at the terminal that
started the server prompt the agent and decide approval requests, with no
extra dependencies or tokens. It is the reference chat bridge: it registers
through the same ``clauz3.bridges`` entry point as a third-party bridge, and
``docs/how-to/chat-bridges.md`` walks through this file.

Typed lines are prompts; lines that start with ``/`` are the bridge's own
commands (the server refuses agent slash commands, so ``/`` is free). Run
``/help`` for the list.

Security:

- The terminal's user is the operator. The bridge refuses to start unless
  stdin is a terminal, so a piped or daemonised server is never driven by
  whatever happens to be on its stdin.
- A request is decided only by a command naming it, and only after its card
  (guarantees, coverage gaps and the full program) was printed here. The
  decision is bound to that card through ``shown``.
- Agent and program text is printed with control characters escaped, so it
  cannot move the cursor, recolour or rewrite what the operator sees. Every
  line of agent text starts with ``> ``, so it cannot pass for a card or a
  confirmation from the bridge.
- Input stops when the terminal hangs up or the process that started the
  server exits, so an orphaned server never reads what is typed into the
  shell. ``clauz3 ui`` hands the server its terminal only while it holds the
  terminal in the foreground, and ignores Ctrl-Z while the server reads it.
- Remembered decisions stay in the web UI, which also shows each contract's
  resolved identity and source, and the profile they would change.
- Nothing printed carries a token or the web UI sign-in link.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import sys
from collections.abc import AsyncGenerator, Mapping
from contextlib import ExitStack, aclosing
from functools import partial
from typing import Any, Protocol, TextIO

from clauz3.approvals.decisions import Decision
from clauz3.approvals.descriptions import (
    COVERAGE_LABEL,
    coverage_detail,
    coverage_severity,
)
from clauz3.sessions.bridges import BridgeHost, DecisionRefused

logger = logging.getLogger(__name__)

#: The request fields a decision is bound to: the ones the card prints.
SHOWN_FIELDS = ("program_sha256", "program", "guarantees", "coverage", "target")
#: How often to look for new approval requests, in seconds.
POLL_INTERVAL = 1.0

HELP = """\
Type a prompt to send it to the agent. Commands:
  /status          workspace, agent and pending requests
  /requests        print every pending approval request again
  /approve <id>    approve a printed request once
  /reject <id>     reject a printed request
  /new             start a new conversation
  /stop            stop the current conversation
  /quit            detach this terminal; the server keeps running
  /help            this list"""


def plain(text: object) -> str:
    """``text`` with control characters escaped, safe to print to a terminal.

    >>> plain("ok\\n\\tdone")
    'ok\\n\\tdone'
    >>> plain("\\x1b[2Jfake")
    '\\\\x1b[2Jfake'
    >>> plain("abc\\u202edef")
    'abc\\\\u202edef'
    """
    return "".join(
        ch if ch.isprintable() or ch in "\n\t" else ascii(ch)[1:-1] for ch in str(text)
    )


def bound(record: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of ``record`` a decision is bound to, passed as ``shown``.

    >>> shown = bound({"program_sha256": "ab", "program": "pass", "proofs": []})
    >>> shown["program_sha256"], shown["coverage"], "proofs" in shown
    ('ab', None, False)
    """
    return {key: record.get(key) for key in SHOWN_FIELDS}


def parse_command(line: str) -> tuple[str, list[str]] | None:
    """Split a bridge command into its name and arguments; ``None`` for a prompt.

    >>> parse_command("/approve clr_1")
    ('approve', ['clr_1'])
    >>> parse_command("  /STATUS ")
    ('status', [])
    >>> parse_command("summarise my inbox") is None
    True
    """
    words = line.split()
    if not words or not words[0].startswith("/"):
        return None
    return words[0][1:].lower(), words[1:]


def _guarantee_lines(record: Mapping[str, Any]) -> list[str]:
    """Each guarantee with the sentence the web UI shows for it."""
    guarantees = record.get("guarantees")
    if not isinstance(guarantees, list) or not guarantees:
        return ["  (none declared)"]
    descriptions = record.get("contract_descriptions")
    documentation = record.get("contract_documentation")
    lines = []
    for expression in guarantees:
        details = (
            descriptions.get(str(expression))
            if isinstance(descriptions, dict)
            else None
        )
        sentence = details.get("text") if isinstance(details, dict) else None
        doc = (
            documentation.get(str(expression))
            if isinstance(documentation, dict)
            else None
        )
        if not sentence and isinstance(doc, str) and doc.strip():
            sentence = doc.strip().split("\n\n", 1)[0]
        lines.append(f"  - {plain(expression)}")
        if sentence:
            lines.append(f"    {plain(sentence)}")
    return lines


def _warning_lines(record: Mapping[str, Any]) -> list[str]:
    """Coverage gaps, worst first, then the web UI's other notes."""
    coverage = record.get("coverage")
    entries = [e for e in coverage if isinstance(e, dict)] if coverage else []
    lines = [
        f"  ! {plain(entry.get('domain', '?'))}: "
        + plain(
            COVERAGE_LABEL.get(str(entry.get("status")), str(entry.get("status")))
            + coverage_detail(entry)
        )
        for entry in sorted(entries, key=coverage_severity, reverse=True)
        if entry.get("status") != "covered"
    ]
    mocks = record.get("library_mock_declarations")
    declared = mocks.get("declared_mock") if isinstance(mocks, dict) else None
    if declared:
        lines.append("  ! Includes simulated tools: " + plain(", ".join(declared)))
    if record.get("approvals_paused"):
        lines.append("  ! Automatic approvals are paused in this conversation.")
    if record.get("profile_error"):
        lines.append(f"  ! {plain(record['profile_error'])}")
    return lines


def render_request(record: Mapping[str, Any]) -> str:
    """The approval card: guarantees, coverage gaps and the whole program.

    >>> print(render_request({
    ...     "request_id": "clr_1",
    ...     "target": "main",
    ...     "program": "send(to='a@example.org')",
    ...     "guarantees": ["only_to(['a@example.org'])"],
    ...     "contract_descriptions": {
    ...         "only_to(['a@example.org'])": {"text": "Mail goes only to a."}
    ...     },
    ...     "coverage": [
    ...         {"domain": "fs", "status": "required_gap",
    ...          "missing_required": ["no_writes"]},
    ...         {"domain": "email", "status": "covered"},
    ...     ],
    ... }))
    == Approval request clr_1 (main) ==
    Guarantees:
      - only_to(['a@example.org'])
        Mail goes only to a.
    Warnings:
      ! fs: required missing: no_writes not proved
    Program:
      | send(to='a@example.org')
    Decide with /approve clr_1 or /reject clr_1
    """
    request_id = plain(record.get("request_id"))
    lines = [
        f"== Approval request {request_id} ({plain(record.get('target') or 'main')}) =="
    ]
    lines += ["Guarantees:", *_guarantee_lines(record)]
    if warnings := _warning_lines(record):
        lines += ["Warnings:", *warnings]
    lines.append("Program:")
    lines += [f"  | {line}" for line in plain(record.get("program", "")).splitlines()]
    lines.append(f"Decide with /approve {request_id} or /reject {request_id}")
    return "\n".join(lines)


def read_input(fd: int) -> bytes:
    """What is ready on ``fd``; ``b""`` at end of input or when it hung up."""
    try:
        return os.read(fd, 65536)
    except OSError as exc:
        # A terminal that hung up (closed window, dropped ssh) reads as EIO.
        if exc.errno != errno.EIO:
            raise
        return b""


async def read_lines(fd: int) -> AsyncGenerator[str]:
    """Lines from ``fd`` as they arrive, without blocking the event loop.

    The event loop watches the descriptor and reads only when input is ready,
    so no thread is left blocked on stdin when the bridge stops. Input ends at
    end of file, on a hangup, or when the process that started this one
    exits: an orphaned server must not read what is typed into the shell.
    """
    loop = asyncio.get_running_loop()
    chunks: asyncio.Queue[bytes] = asyncio.Queue()
    parent = os.getppid()

    def readable() -> None:
        chunk = read_input(fd) if os.getppid() == parent else b""
        if not chunk:
            loop.remove_reader(fd)
        chunks.put_nowait(chunk)

    loop.add_reader(fd, readable)
    pending = b""
    try:
        while chunk := await chunks.get():
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                yield line.decode(errors="replace")
        if pending:
            yield pending.decode(errors="replace")
    finally:
        loop.remove_reader(fd)


class Terminal(Protocol):
    """What the bridge needs from stdin."""

    def isatty(self) -> bool: ...

    def fileno(self) -> int: ...


class TerminalBridge:
    """Prompt the agent and decide approvals from the server's own terminal."""

    def __init__(
        self, host: BridgeHost, stdin: Terminal, out: TextIO | None = None
    ) -> None:
        """``out`` defaults to the terminal ``stdin`` reads from."""
        self.host = host
        self.stdin = stdin
        self.given_out = out
        self.out: TextIO
        # (turn, text) of the prompt this terminal submitted, until the
        # conversation echoes it; only that turn's output is mirrored.
        self.started: tuple[int, str] | None = None
        self.mirroring = False
        # Pending requests whose card was printed here, as printed.
        self.shown: dict[str, dict[str, Any]] = {}
        # Whether agent text was written without a newline yet.
        self.line_open = False
        # Listing and deciding take turns, so a card decided here is never
        # printed again from a listing taken before the decision.
        self.cards = asyncio.Lock()

    def say(self, text: str) -> None:
        """Print a whole line, after ending any streamed agent text."""
        if self.line_open:
            self.out.write("\n")
            self.line_open = False
        self.out.write(text + "\n")
        self.out.flush()

    async def run(self) -> None:
        if not self.stdin.isatty():
            logger.warning(
                "Terminal bridge not started: stdin is not a terminal, so there "
                "is no operator at it"
            )
            return
        with ExitStack() as stack:
            # `clauz3 ui` sends the service's stdout to its log, so by default
            # the bridge writes to the terminal itself.
            # O_NOCTTY: writing must not make it the server's controlling
            # terminal, which would send it the terminal's Ctrl-C and hangup.
            self.out = self.given_out or stack.enter_context(
                open(
                    os.open(os.ttyname(self.stdin.fileno()), os.O_WRONLY | os.O_NOCTTY),
                    "w",
                    encoding="utf-8",
                )
            )
            await self.attach()

    async def attach(self) -> None:
        self.say("Terminal bridge attached. Type a prompt, or /help.")
        tasks = [
            asyncio.create_task(self.read_commands()),
            asyncio.create_task(self.follow_events()),
            asyncio.create_task(self.watch_requests()),
        ]
        # Input ending detaches the bridge. So does a failure in any task:
        # the bridge must not look attached while cards no longer appear.
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
        for task in done:
            if error := task.exception():
                self.say(f"Terminal bridge stopped: {plain(error)}")
                raise error
        self.say("Terminal bridge detached; the server keeps running.")

    async def read_commands(self) -> None:
        async with aclosing(read_lines(self.stdin.fileno())) as lines:
            async for line in lines:
                if not await self.handle_line(line):
                    return

    async def handle_line(self, line: str) -> bool:
        """Act on one typed line; ``False`` detaches the bridge."""
        if not line.strip():
            return True
        command = parse_command(line)
        if command is None:
            await self.prompt(line.strip())
            return True
        name, args = command
        if name == "quit":
            return False
        if name in ("approve", "reject"):
            if len(args) != 1:
                self.say(f"Name one request: /{name} <id>")
                return True
            decision = (
                Decision.APPROVED_ONCE if name == "approve" else Decision.REJECTED
            )
            await self.decide(args[0], decision)
        elif name == "requests":
            await self.print_requests(again=True)
        elif name == "status":
            self.print_status()
        elif name == "new":
            await self.new()
        elif name == "stop":
            await self.host.conversation().close()
            self.mirroring = False
            self.say("Stopped the conversation.")
        elif name == "help":
            self.say(HELP)
        else:
            self.say(
                f"Unknown command {plain(line.strip())}. Agent slash commands are "
                "disabled; /help lists this terminal's commands."
            )
        return True

    async def prompt(self, text: str) -> None:
        await self.host.start_conversation()
        conversation = self.host.conversation()
        turn = conversation.turn + 1
        try:
            conversation.submit(text)
        except ValueError as exc:
            # Busy, not ready, or too long. A failed startup explains itself
            # better than "not ready".
            reason = conversation.state().get("error") or exc
            self.say(f"Not sent: {plain(reason)}")
            return
        self.started = (turn, text)

    async def new(self) -> None:
        try:
            await self.host.new_conversation()
        except ValueError as exc:
            self.say(f"Not started: {plain(exc)}")
            return
        self.mirroring = False
        self.say("Started a new conversation.")

    def print_status(self) -> None:
        state = self.host.conversation().state()
        self.say(
            f"Workspace: {plain(state.get('cwd'))}\n"
            f"Agent: {plain(state.get('agentLabel'))}, "
            f"{'busy' if state.get('busy') else 'idle'} (turn {state.get('turn')})\n"
            f"Libraries: {plain(', '.join(state.get('libraries') or []) or 'none')}\n"
            f"Pending requests: {plain(', '.join(self.shown) or 'none')}"
        )

    async def follow_events(self) -> None:
        """Mirror the turns this terminal started, as plain text."""
        while True:
            message = await self.host.events.get()
            params = message.get("params")
            params = params if isinstance(params, dict) else {}
            method = message.get("method")
            if method == "clauz3/user":
                # A browser turn, or a later one, is not mirrored.
                self.mirroring = (params.get("turn"), params.get("text")) == (
                    self.started
                )
                self.started = None
            elif method == "session/update" and self.mirroring:
                self.print_update(params.get("update"))
            elif method == "clauz3/turn_end" and self.mirroring:
                self.mirroring = False
                self.say("")
            elif method == "clauz3/notice" and self.mirroring:
                self.say(f"[notice] {plain(params.get('text'))}")
            elif method == "clauz3/state" and self.mirroring:
                if params.get("error"):
                    self.say(f"[error] {plain(params['error'])}")
                if params.get("ended") or params.get("error"):
                    self.mirroring = False

    def print_update(self, update: object) -> None:
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        content = update.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict):
            self.print_agent(plain(content.get("text", "")))
        elif kind == "tool_call":
            self.say(f"[tool] {plain(update.get('title', ''))}")

    def print_agent(self, text: str) -> None:
        """Stream agent text with every line marked ``> ``.

        Only the bridge writes at the start of a line, so the agent cannot
        print something that looks like an approval card or a confirmation.
        """
        for index, part in enumerate(text.split("\n")):
            if index:
                self.out.write("\n")
                self.line_open = False
            if part:
                self.out.write(part if self.line_open else "> " + part)
                self.line_open = True
        self.out.flush()

    async def watch_requests(self) -> None:
        """Print each new approval request as soon as it is listed."""
        while True:
            await self.print_requests(again=False)
            await asyncio.sleep(POLL_INTERVAL)

    async def print_requests(self, *, again: bool) -> None:
        """Print pending requests' cards: only new ones, or ``again`` all."""
        async with self.cards:
            # The hook takes the approval service's lock: keep it off the loop.
            records = await asyncio.to_thread(self.host.list_requests)
            self.print_cards(records, again=again)

    def print_cards(self, records: list[dict[str, Any]], *, again: bool) -> None:
        pending = {
            str(r["request_id"]): r for r in records if r.get("status") == "pending"
        }
        for request_id in [r for r in self.shown if r not in pending]:
            del self.shown[request_id]
            self.say(f"Request {plain(request_id)} is no longer pending.")
        for request_id, record in pending.items():
            printed = self.shown.get(request_id)
            # A request whose card fields changed is printed again, so the
            # decision is always bound to the latest card on screen.
            if again or printed is None or bound(printed) != bound(record):
                self.shown[request_id] = record
                self.say(render_request(record))
        if again and not pending:
            self.say("No pending approval requests.")

    async def decide(self, request_id: str, decision: Decision) -> None:
        async with self.cards:
            await self.decide_card(request_id, decision)

    async def decide_card(self, request_id: str, decision: Decision) -> None:
        record = self.shown.get(request_id)
        if record is None:
            self.say(
                f"No pending request {plain(request_id)} was printed here; "
                "/requests lists them."
            )
            return
        try:
            # decide_request may write the profile store: run it in a thread.
            await asyncio.to_thread(
                partial(
                    self.host.decide_request, request_id, decision, shown=bound(record)
                )
            )
        except DecisionRefused as exc:
            if exc.status in (404, 409):
                # Gone, decided elsewhere or changed: this card is stale.
                self.shown.pop(request_id, None)
            self.say(f"Not recorded ({exc.status}): {plain(exc.detail)}")
            return
        self.shown.pop(request_id, None)
        verb = "Approved" if decision is Decision.APPROVED_ONCE else "Rejected"
        self.say(f"{verb} {plain(request_id)}.")


def create_bridge(host: BridgeHost) -> TerminalBridge:
    """The ``terminal`` entry point in the ``clauz3.bridges`` group."""
    return TerminalBridge(host, sys.stdin)
