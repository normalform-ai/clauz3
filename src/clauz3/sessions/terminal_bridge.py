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
  stdin is a terminal, or is ``clauz3 ui`` relaying its own foreground
  terminal, so a piped or daemonised server is never driven by whatever
  happens to be on its stdin.
- A request is decided only by a command naming it, and only after its card
  (guarantees, coverage gaps and the full program) was printed here. The
  decision is bound to that card through ``shown``.
- Agent and program text is printed with control characters escaped, so it
  cannot move the cursor, recolour or rewrite what the operator sees. Every
  line of agent text starts with ``> ``, so it cannot pass for a card or a
  confirmation from the bridge.
- Under ``clauz3 ui`` the server never reads the terminal itself. The
  launcher, which the shell's job control governs, reads it and relays the
  lines, so a suspended or backgrounded ``clauz3 ui`` stops reading and the
  shell gets its input back; when the launcher exits, input ends.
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
    notice_lines,
    scope_note,
)
from clauz3.approvals.descriptions import (
    warning_lines as value_warning_lines,
)
from clauz3.sessions.bridges import BridgeHost, DecisionRefused

logger = logging.getLogger(__name__)

#: The request fields a decision is bound to: every one the card prints.
SHOWN_FIELDS = (
    "program_sha256",
    "program",
    "target",
    "guarantees",
    "contract_descriptions",
    "contract_documentation",
    "contract_identities",
    "contract_scopes",
    "value_warnings",
    "coverage",
    "library_mock_declarations",
    "approvals_paused",
    "profile_error",
    "domain_notices",
    "domain_notices_unverified",
    "domain_notices_submitted",
)
#: Set by ``clauz3 ui`` when it relays its terminal: where to write.
TERMINAL_ENV = "CLAUZ3_TERMINAL"
#: Set with it: a descriptor to write one byte to once the bridge listens,
#: and to close when it detaches. Until then ``clauz3 ui`` relays nothing.
TERMINAL_ATTACHED_ENV = "CLAUZ3_TERMINAL_ATTACHED"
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
    r"""``text`` as one line, safe to print to a terminal.

    Newlines and every other control or format character are escaped, so an
    untrusted value can neither start a line of its own nor move the cursor,
    recolour or rewrite what the operator sees. Multi-line text (the program,
    the agent's reply) is split into lines first, and each line marked.

    >>> plain("ok\tdone")
    'ok\tdone'
    >>> plain("title\n== Approval request clr_1 (main) ==")
    'title\\n== Approval request clr_1 (main) =='
    >>> plain("\x1b[2Jfake\rabc\u202edef")
    '\\x1b[2Jfake\\rabc\\u202edef'
    """
    return "".join(
        ch if ch.isprintable() or ch == "\t" else ascii(ch)[1:-1] for ch in str(text)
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
    identities = record.get("contract_identities")
    scopes = record.get("contract_scopes")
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
        identity = (
            identities.get(str(expression)) if isinstance(identities, dict) else None
        )
        lines.append(f"  - {plain(expression)}")
        lines += [
            f"    ! {plain(text)}" for text in value_warning_lines(record, expression)
        ]
        if sentence:
            lines.append(f"    {plain(sentence)}")
        if (note := scope_note(scopes, expression)) is not None:
            lines.append(f"    {note}")
        lines.append(f"    {_identity_line(identity)}")
    return lines


def _identity_line(identity: object) -> str:
    """Which contract a guarantee resolved to, as the web UI states it.

    >>> _identity_line({"symbol": "email.only", "call": "only(...)",
    ...                 "library": "email", "mock": "mock"})
    'Resolved contract: email.only (email, mock)'
    >>> _identity_line(None)
    'Resolved identity not recorded.'
    """
    if not isinstance(identity, dict) or not all(
        isinstance(identity.get(key), str) for key in ("symbol", "call")
    ):
        return "Resolved identity not recorded."
    origin = identity.get("title") or identity.get("library") or "library"
    mock = identity.get("mock")
    badge = f", {mock}" if mock in ("mock", "mixed") else ""
    return f"Resolved contract: {plain(identity['symbol'])} ({plain(origin)}{badge})"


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
    errors = mocks.get("errors") if isinstance(mocks, dict) else None
    if errors:
        lines.append("  ! Could not inspect all sources: " + plain("; ".join(errors)))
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
    ...     "contract_identities": {
    ...         "only_to(['a@example.org'])": {
    ...             "symbol": "email.contracts.only_to", "call": "only_to(...)",
    ...             "library": "email",
    ...         }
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
        Resolved contract: email.contracts.only_to (email)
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
    if notices := notice_lines(record):
        # A library's fixed disclosure, such as a hand-off's, as the web UI
        # shows it; never dropped, and marked when it is not verified.
        heading, sentences = notices
        lines += [f"{heading}:", *(f"  * {plain(text)}" for text in sentences)]
    if warnings := _warning_lines(record):
        lines += ["Warnings:", *warnings]
    lines.append("Program:")
    program = str(record.get("program") or "").rstrip("\n")
    lines += [f"  | {plain(line)}" for line in program.split("\n")]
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
    end of file or when the terminal hangs up.
    """
    loop = asyncio.get_running_loop()
    chunks: asyncio.Queue[bytes] = asyncio.Queue()

    def readable() -> None:
        chunk = read_input(fd)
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


def operator_terminal(stdin: Terminal) -> str | None:
    """The terminal the operator types at, or ``None`` when there is none.

    Either stdin is that terminal, or ``clauz3 ui`` relays it to stdin and
    names it in ``CLAUZ3_TERMINAL``; the launcher sets that only while it is
    the foreground job of an interactive terminal.
    """
    if relayed := os.environ.get(TERMINAL_ENV):
        return relayed
    return os.ttyname(stdin.fileno()) if stdin.isatty() else None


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
        # The descriptor clauz3 ui waits on before relaying (see run).
        self.attached: int | None = None
        # Mailbox ids of the prompts this terminal submitted that have not
        # started yet; only their turns are mirrored.
        self.started: set[str] = set()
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
        if attached := os.environ.get(TERMINAL_ATTACHED_ENV):
            self.attached = int(attached)
        try:
            await self.start()
        finally:
            if self.attached is not None:
                # clauz3 ui stops relaying before it reads another line.
                os.close(self.attached)
            if not self.stdin.isatty():
                # Ending the relay tells clauz3 ui to stop reading the
                # terminal; /dev/null keeps descriptor 0 from being reused.
                devnull = os.open(os.devnull, os.O_RDONLY)
                os.dup2(devnull, self.stdin.fileno())
                os.close(devnull)

    async def start(self) -> None:
        terminal = operator_terminal(self.stdin)
        if terminal is None:
            logger.warning(
                "Terminal bridge not started: stdin is not a terminal, so there "
                "is no operator at it"
            )
            return
        await self.write_to(terminal)

    async def write_to(self, terminal: str) -> None:
        with ExitStack() as stack:
            if self.given_out is None:
                # O_NOCTTY: writing must not make it the server's controlling
                # terminal, which would send the server its Ctrl-C and hangup.
                fd = os.open(terminal, os.O_WRONLY | os.O_NOCTTY)
                self.out = stack.enter_context(open(fd, "w", encoding="utf-8"))
                if not self.out.isatty():
                    logger.warning(
                        "Terminal bridge not started: %s is not a terminal",
                        terminal,
                    )
                    return
            else:
                self.out = self.given_out
            await self.attach()

    async def attach(self) -> None:
        self.say("Terminal bridge attached. Type a prompt, or /help.")
        if self.attached is not None:
            os.write(self.attached, b"1")  # clauz3 ui may start relaying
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
            # Let every task finish (and close its input) before output closes.
            await asyncio.gather(*tasks, return_exceptions=True)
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
        try:
            queued = conversation.submit(text)
        except ValueError as exc:
            # Stopped, a slash command, or too long. A failed startup explains
            # itself better than "not ready".
            reason = conversation.state().get("error") or exc
            self.say(f"Not sent: {plain(reason)}")
            return
        # submit publishes the turn's start before it returns, but this task
        # does not yield in between, so the id is recorded first.
        self.started.add(queued["id"])
        if queued["position"]:
            self.say(f"Queued at position {queued['position']}; it runs in turn.")

    async def new(self) -> None:
        try:
            await self.host.new_conversation()
        except ValueError as exc:
            self.say(f"Not started: {plain(exc)}")
            return
        self.mirroring = False
        self.started.clear()
        self.say("Started a new conversation.")

    def print_status(self) -> None:
        state = self.host.conversation().state()
        self.say(
            f"Workspace: {plain(state.get('cwd'))}\n"
            f"Agent: {plain(state.get('agentLabel'))}, "
            f"{'busy' if state.get('busy') else 'idle'} (turn {state.get('turn')})\n"
            f"Libraries: {plain(', '.join(state.get('libraries') or []) or 'none')}\n"
            f"Queued messages: {len(state.get('queue') or [])}"
            f"{' (held)' if state.get('queueHeld') else ''}\n"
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
                # A turn started from the browser is not mirrored.
                self.mirroring = params.get("id") in self.started
                self.started.discard(str(params.get("id")))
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
            self.print_agent(str(content.get("text", "")))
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
                part = plain(part)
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
            changed = printed is not None and bound(printed) != bound(record)
            if changed:
                self.say(
                    f"Request {plain(request_id)} changed; the card below "
                    "replaces the one printed earlier."
                )
            if again or printed is None or changed:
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
