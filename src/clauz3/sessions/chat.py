"""Single-conversation ACP host for the local, operator-owned workspace.

Transport/lifecycle follows AmiGO's WebSocket/stdio architecture. The browser
never supplies process configuration or agent permissions. Approval decisions
still go through the existing authority and signed-receipt API.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import ExitStack, asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketState

from clauz3.approvals.remote import REMOTE_SCOPE, RemoteControl
from clauz3.auth.oauth import OAuthError
from clauz3.credentials import CredentialError
from clauz3.libraries.health import library_problems
from clauz3.libraries.install import InstallError
from clauz3.libraries.workspace import WorkspaceLibraries
from clauz3.sessions import providers
from clauz3.sessions.bridges import (
    DEFAULT_SESSION,
    BridgeFactory,
    BridgeHost,
    DecideRequest,
    Queued,
    bridge_factories,
    enabled_bridge_names,
    run_bridge,
)
from clauz3.sessions.files import browse
from clauz3.sessions.history import ConversationStore
from clauz3.sessions.runs import STATUS_FILE_ENV
from clauz3.sessions.workspaces import Workspaces
from clauz3.source import SourceError

ADAPTER_VERSION = "0.89.1"
MAX_MESSAGE = 2_000_000
MAX_HISTORY = 8_000_000
MAX_QUEUE = 20
DEFAULT_MAX_SESSIONS = 4
MAX_SESSION_KEY = 256
HISTORY_NOTICE = (
    "Transcript storage limit reached. This action can finish, but later output "
    "will not be saved. Start a new conversation before sending another prompt."
)
logger = logging.getLogger(__name__)

SESSION_TOOLS = tuple(
    f"mcp__clauz3__{name}"
    for name in ("run", "status", "tools", "libraries", "list_skills", "read_skill")
)
TERMINAL_PHASES = {
    "completed",
    "failed",
    "refused",
    "cancelled",
    "approval_expired",
}
LIBRARIES_CHANGED = (
    "This conversation's libraries changed since it last ran. Its history is "
    "saved; continue with the current libraries or start a new conversation."
)
SESSIONS_HOLD_LIBRARIES = (
    "Other sessions are running with this workspace's current libraries. "
    "Stop them, then start a new conversation."
)
NO_SHARED_LIBRARIES = (
    "This workspace's libraries are not loaded. Start or select a "
    "conversation in the browser, then start a new conversation here."
)


class ChatConfig(BaseModel):
    tutorial: bool = False
    agent: str = "claude"
    unrestricted: bool = False
    # Workspace edit: the protected-path rules for the agent's editor (Pi's
    # Clauz3-owned editor, Claude's deny rules), or None for restricted. A
    # server default for new conversations; each conversation keeps its own.
    workspace_edit: dict[str, list[str]] | None = None
    # Project-relative --policy and --skills-dir paths that are protected too.
    protected_extra: list[str] = []
    # Whether this server offers workspace edit (clauz3 ui/start --workspace-edit):
    # then every bridge it issues carries the project's protected-path
    # snapshot, so no conversation in the workspace runs unchecked.
    workspace_edit_available: bool = False
    select_provider: bool = False
    command: list[str]
    cwd: str
    bridge: list[str]
    runner_env: dict[str, str]
    status_file: str
    history_file: str | None = None
    library_fingerprint: str = ""
    startup_error: str = ""
    # Automatic approvals stay paused once a started conversation gains code.
    approvals_paused: bool = False
    libraries_changed: bool = False
    # Defaults dropped because they are no longer installed; reported once.
    dropped_libraries: list[str] = []
    # Selected libraries that cannot be loaded; every program is refused.
    library_problems: list[str] = []
    manage_libraries: bool = False
    show_libraries: bool = False
    libraries: list[str] = []
    model: str | None = None
    prompt: str | None = None
    browser_url: str | None = None
    # Live agent processes across every session of the server.
    max_sessions: int = Field(default=DEFAULT_MAX_SESSIONS, ge=1)


def adapter_problem(executable: str) -> str:
    """Why this adapter cannot be trusted, or an empty string if it can.

    Unknown releases must be reviewed before trusting their SDK forwarding.
    """
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            env=agent_environment(),
        )
    except subprocess.TimeoutExpired:
        return "ACP adapter version check timed out"
    if result.returncode or result.stdout.strip() != ADAPTER_VERSION:
        return (
            f"UI requires claude-agent-acp {ADAPTER_VERSION}; install with "
            f"npm install -g @agentclientprotocol/claude-agent-acp@{ADAPTER_VERSION}"
        )
    return ""


def check_adapter(executable: str) -> None:
    if problem := adapter_problem(executable):
        raise ValueError(problem)


def agent_environment() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CLAUZ3_APPROVAL")
        and key
        not in {
            "CLAUZ3_UI_CONFIG",
            STATUS_FILE_ENV,
            "CLAUZ3_SESSION_LIFETIME_SOCKET",
            "CLAUZ3_SERVICE_ALLOWED_HOSTS",
            "CLAUZ3_BROWSER_URL",
            "CLAUZ3_ALLOWED_HOSTS",
            "CLAUZ3_DOT_DECISION_TOKEN",
            "CLAUZ3_TERMINAL",
            "CLAUZ3_TERMINAL_ATTACHED",
        }
    }
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    return env


def session_parameters(
    config: ChatConfig, lifetime_socket: str | None = None
) -> dict[str, Any]:
    from clauz3.sessions.launcher import SESSION_INSTRUCTIONS

    providers.check_mode(config.agent, config.unrestricted, browser_ui=True)
    options: dict[str, Any] = {
        "tools": [],
        "allowedTools": list(SESSION_TOOLS),
        "settingSources": [],
        "strictMcpConfig": True,
        "allowDangerouslySkipPermissions": False,
        "plugins": [],
        "settings": {
            "disableAllHooks": True,
            "disableClaudeAiConnectors": True,
            "enabledPlugins": {},
        },
        "extraArgs": {"disable-slash-commands": None, "no-chrome": None},
        "systemPrompt": {
            "type": "preset",
            "preset": "claude_code",
            "append": SESSION_INSTRUCTIONS
            + "Agent slash commands are disabled in this browser workspace. "
            "If the bridge is unavailable, ask the user to exit and restart "
            "clauz3 ui. ",
        },
    }
    if config.workspace_edit is not None and (
        not config.workspace_edit or "--protected-snapshot" not in config.bridge
    ):
        # The tier is chosen but not armed: never hand it to an agent.
        raise ValueError("Workspace edit was not armed for this conversation")
    if config.workspace_edit is not None and config.agent == "claude":
        # The same tool surface and deny rules as clauz3 start --workspace-edit.
        from clauz3.sessions.launcher import CLAUDE_SESSION_SETTINGS
        from clauz3.sessions.workspace_edit import (
            CLAUDE_EDIT_TOOLS,
            INSTRUCTIONS,
        )

        options["tools"] = list(CLAUDE_EDIT_TOOLS)
        options["allowedTools"] = [*SESSION_TOOLS, *CLAUDE_EDIT_TOOLS]
        options["settings"] = {
            **CLAUDE_SESSION_SETTINGS,
            # Computed and probed when the conversation armed.
            "permissions": {"deny": config.workspace_edit["claudeDeny"]},
        }
        options["extraArgs"] = {**options["extraArgs"], "restricted": None}
        # One file-access rule, as clauz3 start chooses it: the tier's own.
        options["systemPrompt"]["append"] += INSTRUCTIONS
    if config.workspace_edit is None:
        options["systemPrompt"]["append"] += "All effects go through clauz3 run."
    if config.model:
        options["model"] = config.model
    parameters: dict[str, Any] = {
        "cwd": config.cwd,
        "mcpServers": [
            {
                "name": "clauz3",
                "command": config.bridge[0],
                "args": config.bridge[1:],
                "env": [
                    {"name": k, "value": v}
                    for k, v in {
                        **config.runner_env,
                        STATUS_FILE_ENV: config.status_file,
                        **(
                            {"CLAUZ3_SESSION_LIFETIME_SOCKET": lifetime_socket}
                            if lifetime_socket
                            else {}
                        ),
                    }.items()
                ],
            }
        ],
    }
    if config.agent == "claude":
        # The existing Claude browser contract remains restricted.
        parameters["_meta"] = {"claudeCode": {"options": options}}
    elif config.agent in {"agy", "pi"}:
        meta: dict[str, Any] = {
            "model": config.model,
            "instructions": SESSION_INSTRUCTIONS,
            "unrestricted": config.unrestricted,
        }
        if config.workspace_edit is not None:
            from clauz3.sessions.workspace_edit import PI_INSTRUCTIONS

            meta["workspace_edit"] = config.workspace_edit
            meta["instructions"] = SESSION_INSTRUCTIONS + PI_INSTRUCTIONS
        parameters["_meta"] = {"clauz3": meta}
    return parameters


class Conversation:
    def __init__(
        self,
        config: ChatConfig,
        store: ConversationStore | None = None,
        saved: dict[str, Any] | None = None,
    ) -> None:
        self.config = config
        self.provider_inventory = (
            providers.inventory(
                config.unrestricted, server=config.workspace_edit_available
            )
            if config.select_provider
            else []
        )
        self.store = store
        self.identifier = saved["id"] if saved else store.create() if store else ""
        self.resume_id: str | None = None
        self.loading = False
        # The conversation's own mode, not the server's: a saved chat keeps its
        # mode until a fresh agent session starts under this server's flag.
        self.unrestricted = (
            bool(saved["state"].get("unrestricted")) if saved else config.unrestricted
        )
        self.saved_state = ""
        # A workspace-edit conversation's first protected-path snapshot: kept
        # with the conversation so a resume refuses changes made since.
        self.protected_snapshot: str | None = (
            saved["state"].get("protectedSnapshot") if saved else None
        )
        self.snapshot_saved = self.protected_snapshot is not None
        self.process: asyncio.subprocess.Process | None = None
        self.tasks: list[asyncio.Task[None]] = []
        self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.bridge_calls: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self.history_bytes = 0
        self.history_limited = bool(saved and saved["state"].get("historyLimited"))
        # Library changes the agent has not heard about yet; reported as a note
        # prepended to the next prompt.
        self.library_changes: list[str] = (
            list(saved["state"].get("libraryChanges", [])) if saved else []
        )
        # The mailbox: prompts waiting for the current turn (and its runs) to
        # finish. Saved with the conversation state, so it survives a restart.
        self.queue: list[dict[str, str]] = (
            [
                {"id": item["id"], "text": item["text"]}
                for item in saved["state"].get("queue", [])
            ]
            if saved
            else []
        )
        # A held mailbox waits for the operator: a restored queue may be stale,
        # and one behind a failed turn would only fail too. Sending a message
        # or resume_queue() releases it.
        self.held = bool(self.queue)
        self.subscriber: asyncio.Queue[dict[str, Any]] | None = None
        self.observers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.next_id = 0
        self.session_id: str | None = None
        self.turn = 0
        self.saw_turn_output = False
        self.busy = False
        self.ended = False
        self.closed = False
        self.close_lock = asyncio.Lock()
        self.error = ""
        self.resume_error = ""
        self.lock = asyncio.Lock()
        self.writer_lock = asyncio.Lock()
        self.run_turns: dict[str, int] = {}
        self.last_runs: list[dict[str, Any]] = []
        self.archived_runs: list[dict[str, Any]] = []
        self.lifetime: int | None = None
        self.lifetime_server: asyncio.AbstractServer | None = None
        self.lifetime_directory: tempfile.TemporaryDirectory[str] | None = None
        self.bridges: set[asyncio.StreamWriter] = set()
        # Set by the session manager: why this conversation may not start its
        # agent now ("" when it may), and whether another session's work holds
        # its mailbox back.
        self.admission: Callable[[], str] = lambda: ""
        self.waiting: Callable[[], str] = lambda: ""
        if saved:
            self.history = saved["history"]
            self.history_bytes = sum(len(json.dumps(m).encode()) for m in self.history)
            self.turn = max(
                [saved["state"].get("turn", 0)]
                + [
                    m["params"]["turn"]
                    for m in self.history
                    if m["method"] == "clauz3/user"
                ]
            )
            # Startup notifications (e.g. available commands) are history too,
            # but adapters may not persist a session until its first prompt.
            if self.turn:
                self.resume_id = saved["state"].get("sessionId")
            self.last_runs = saved["state"].get("runs", [])
            self.archived_runs = self.last_runs.copy()
            for run in self.last_runs:
                self.run_turns[run["run_id"]] = run.get("turn", 0)
                if run.get("phase") not in TERMINAL_PHASES:
                    run["phase"] = "cancelled"

    def persist(self) -> None:
        if self.store:
            state = self.state()
            state.pop("providers")
            state["sessionId"] = self.session_id or self.resume_id
            state["libraryChanges"] = self.library_changes
            encoded = json.dumps(state)
            # The snapshot is large and fixed: left out of the per-message
            # comparison, and added to every save (a save replaces the state).
            snapshot_due = (
                self.protected_snapshot is not None and not self.snapshot_saved
            )
            if encoded != self.saved_state or snapshot_due:
                if self.protected_snapshot is not None:
                    state["protectedSnapshot"] = self.protected_snapshot
                self.store.save(self.identifier, state)
                self.saved_state = encoded
                self.snapshot_saved = self.protected_snapshot is not None

    def runs(self) -> list[dict[str, Any]]:
        try:
            raw = Path(self.config.status_file).read_text()
            records = json.loads(raw) if len(raw) <= MAX_MESSAGE else []
        except (OSError, ValueError):
            records = self.last_runs
        if not isinstance(records, list):
            records = []
        for record in records:
            run_id = str(record.get("run_id", ""))
            record["turn"] = self.run_turns.setdefault(run_id, self.turn)
            if self.ended and record.get("phase") not in TERMINAL_PHASES:
                record["phase"] = "cancelled"
        self.last_runs = records
        # Older turns belong to this conversation even after a new bridge starts.
        current_ids = {r["run_id"] for r in records}
        records = [
            r for r in self.archived_runs if r["run_id"] not in current_ids
        ] + records
        return records

    def state(self) -> dict[str, Any]:
        selected = providers.PROVIDERS.get(self.config.agent)
        return {
            "agent": self.config.agent,
            "agentLabel": selected.label if selected else self.config.agent,
            "unrestricted": self.unrestricted,
            "workspaceEdit": self.config.workspace_edit is not None,
            "providers": self.provider_inventory,
            "conversationId": self.identifier,
            "sessionId": self.session_id,
            "busy": self.busy,
            "historyLimited": self.history_limited,
            "ended": self.closed,
            "stopping": self.ended and not self.closed,
            "error": self.error,
            "resumeError": self.resume_error,
            "turn": self.turn,
            "queue": [
                {**item, "position": position}
                for position, item in enumerate(self.queue, 1)
            ],
            "queueHeld": self.held,
            # The session whose turn or run holds the mailbox back, if any.
            "waitingFor": self.waiting() if self.queue and not self.busy else "",
            "cwd": self.config.cwd,
            "libraries": self.config.libraries,
            "libraryFingerprint": self.config.library_fingerprint,
            "librariesChanged": self.config.libraries_changed,
            "approvalsPaused": self.config.approvals_paused,
            "showLibraries": self.config.show_libraries,
            "requestedModel": self.config.model,
            "model": self.config.model or "Agent default",
            "browserUrl": self.config.browser_url,
            "runs": self.runs(),
        }

    def publish(self, message: dict[str, Any], *, retain: bool = True) -> None:
        if message.get("method") == "session/update":
            params = message.get("params")
            update = params.get("update") if isinstance(params, dict) else None
            if isinstance(update, dict) and update.get("sessionUpdate") in (
                "agent_message_chunk",
                "tool_call",
            ):
                self.saw_turn_output = True
        if retain:
            size = len(json.dumps(message).encode())
            if self.history_limited or self.history_bytes + size > MAX_HISTORY:
                if not self.history_limited:
                    self.history_limited = True
                    self.publish(
                        {"method": "clauz3/notice", "params": {"text": HISTORY_NOTICE}},
                        retain=False,
                    )
            else:
                self.history_bytes += size
                if self.store:
                    self.store.append(self.identifier, message)
                self.history.append(message)
        self.persist()
        if self.subscriber is not None:
            if self.subscriber.full():
                # Reconnect reconstructs from retained history; never block the agent.
                while not self.subscriber.empty():
                    self.subscriber.get_nowait()
                self.subscriber.put_nowait(
                    {
                        "method": "clauz3/restore",
                        "params": {
                            "history": list(self.history),
                            **self.state(),
                        },
                    }
                )
            else:
                self.subscriber.put_nowait(message)
        # Chat bridges' queues are unbounded: they must not lose a turn_end.
        for observer in tuple(self.observers):
            observer.put_nowait(message)

    def changed(self) -> None:
        self.publish({"method": "clauz3/state", "params": self.state()}, retain=False)

    async def write(self, message: dict[str, Any]) -> None:
        async with self.writer_lock:
            if self.process is None or self.process.stdin is None or self.ended:
                raise ValueError("Agent session is not running")
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            await self.process.stdin.drain()

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        identifier = self.next_id
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self.pending[identifier] = future
        try:
            await self.write(
                {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}
            )
            return await future
        finally:
            self.pending.pop(identifier, None)

    def bridge_permission(self, params: object) -> dict[str, str]:
        # Codex correlates MCP approvals with previously announced tool calls.
        # Never grant native permissions or infer identity from display titles.
        if not isinstance(params, dict):
            return {"outcome": "cancelled"}
        meta, call, options = (
            params.get("_meta"),
            params.get("toolCall"),
            params.get("options"),
        )
        if (
            self.config.agent == "codex"
            and self.config.unrestricted
            and params.get("sessionId") == self.session_id
            and isinstance(meta, dict)
            and meta.get("is_mcp_tool_approval") is True
            and isinstance(call, dict)
            and isinstance(call.get("toolCallId"), str)
            and call["toolCallId"] in self.bridge_calls
            and isinstance(options, list)
        ):
            for option in options:
                if (
                    isinstance(option, dict)
                    and option.get("kind") == "allow_once"
                    and isinstance(option.get("optionId"), str)
                ):
                    return {"outcome": "selected", "optionId": option["optionId"]}
        return {"outcome": "cancelled"}

    async def read_agent(self) -> None:
        assert self.process and self.process.stdout
        try:
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Invalid ACP response")
                method = message.get("method")
                identifier = message.get("id")
                if method and identifier is not None:
                    permission = self.bridge_permission(message.get("params", {}))
                    # The six MCP tools are preallowed at SDK configuration time.
                    # Unexpected permission requests never become approval grants.
                    response = (
                        {"result": {"outcome": permission}}
                        if method == "session/request_permission"
                        else {
                            "error": {
                                "code": -32601,
                                "message": "Client capability disabled",
                            }
                        }
                    )
                    await self.write({"jsonrpc": "2.0", "id": identifier, **response})
                    if (
                        method == "session/request_permission"
                        and permission["outcome"] == "cancelled"
                    ):
                        self.publish(
                            {
                                "method": "clauz3/notice",
                                "params": {
                                    "text": (
                                        "Unexpected agent tool permission refused. "
                                        "Actions must use the selected Clauz3 tools."
                                    ),
                                },
                            }
                        )
                elif method == "session/update":
                    params = message.get("params")
                    update = params.get("update") if isinstance(params, dict) else None
                    if not isinstance(update, dict):
                        continue
                    raw = update.get("rawInput", {})
                    if (
                        self.config.agent == "codex"
                        and isinstance(raw, dict)
                        and raw.get("server") == "clauz3"
                        and f"mcp__clauz3__{raw.get('tool')}" in SESSION_TOOLS
                        and isinstance(update.get("toolCallId"), str)
                    ):
                        self.bridge_calls.add(update["toolCallId"])
                    if not self.loading:
                        self.publish(message)
                elif type(identifier) is int and identifier in self.pending:
                    future = self.pending[identifier]
                    if not future.done():
                        if "error" in message:
                            error = message["error"]
                            if not isinstance(error, dict):
                                raise ValueError("Invalid ACP error response")
                            future.set_exception(
                                ValueError(str(error.get("message", "Agent error")))
                            )
                        else:
                            result = message.get("result")
                            if not isinstance(result, dict):
                                raise ValueError(
                                    "Invalid ACP result: expected an object"
                                )
                            future.set_result(result)
            if not self.ended:
                raise ValueError(
                    "Agent disconnected. Start a new conversation to retry."
                )
        except Exception as exc:
            self.error = self.error or str(exc) or "Invalid ACP response"
            await self.close()

    async def drain_stderr(self) -> None:
        assert self.process and self.process.stderr
        # Drain continuously without placing credentials or adapter logs in the UI.
        while await self.process.stderr.read(8192):
            pass

    async def start(self) -> None:
        async with self.lock:
            if self.process or self.ended:
                return
            if self.config.startup_error:
                self.error = self.config.startup_error
                await self.close()
                return
            if refusal := self.admission():
                self.error = refusal
                await self.close()
                return
            try:
                providers.check_mode(
                    self.config.agent, self.config.unrestricted, browser_ui=True
                )
                providers.check_runtime(
                    self.config.agent, self.config.command, self.config.unrestricted
                )
            except ValueError as exc:
                self.error = str(exc)
                await self.close()
                return
            env = agent_environment()
            if self.config.agent == "opencode":
                env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
                    {"permission": {"clauz3_*": "allow"}}
                )
            read_fd, self.lifetime = os.pipe()
            try:
                self.lifetime_directory = tempfile.TemporaryDirectory(
                    prefix="clz-life-"
                )
                # AF_UNIX paths are limited to about 104 bytes on macOS. Honour
                # TMPDIR when it fits, otherwise use a short private directory.
                if (
                    len(os.fsencode(str(Path(self.lifetime_directory.name) / "bridge")))
                    > 100
                ):
                    self.lifetime_directory.cleanup()
                    self.lifetime_directory = tempfile.TemporaryDirectory(
                        prefix="clz-life-", dir="/tmp"
                    )
                lifetime_socket = str(Path(self.lifetime_directory.name) / "bridge")

                async def bridge_connected(
                    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
                ) -> None:
                    self.bridges.add(writer)
                    try:
                        await reader.read()
                    finally:
                        self.bridges.discard(writer)
                        writer.close()

                self.lifetime_server = await asyncio.start_unix_server(
                    bridge_connected, path=lifetime_socket
                )
                if self.config.workspace_edit is not None:
                    # Per conversation, before its agent starts.
                    binary = await asyncio.to_thread(self.arm_workspace_edit)
                    if binary is not None:
                        env["CLAUDE_CODE_EXECUTABLE"] = str(binary)
                    env["PATH"] = os.environ["PATH"]
                if self.config.agent in {"agy", "pi"}:
                    # The host removes private bridge files even when Stop kills
                    # the adapter before its own cleanup can run.
                    env["CLAUZ3_NATIVE_DIRECTORY"] = self.lifetime_directory.name
                if self.config.agent == "codex":
                    from clauz3.sessions.launcher import SESSION_INSTRUCTIONS

                    bridge = session_parameters(self.config, lifetime_socket)[
                        "mcpServers"
                    ][0]
                    env["CODEX_CONFIG"] = json.dumps(
                        {
                            "developer_instructions": SESSION_INSTRUCTIONS,
                            "mcp_servers": {
                                "clauz3": {
                                    "command": bridge["command"],
                                    "args": bridge["args"],
                                    "env": {
                                        item["name"]: item["value"]
                                        for item in bridge["env"]
                                    },
                                }
                            },
                        }
                    )
                    env["INITIAL_AGENT_MODE"] = "read-only"
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-P",
                    "-m",
                    "clauz3.sessions.acp_worker",
                    str(read_fd),
                    *self.config.command,
                    cwd=self.config.cwd,
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    limit=MAX_MESSAGE,
                    pass_fds=(read_fd,),
                )
                os.close(read_fd)
                read_fd = -1
                self.tasks = [
                    asyncio.create_task(self.read_agent()),
                    asyncio.create_task(self.drain_stderr()),
                ]
                async with asyncio.timeout(60):
                    result = await self.call(
                        "initialize",
                        {
                            "protocolVersion": 1,
                            "clientCapabilities": {},
                            "clientInfo": {"name": "clauz3", "version": "0.1.2"},
                        },
                    )
                    if result.get("protocolVersion") != 1:
                        raise ValueError("Agent must support ACP v1")
                    capabilities = result.get("agentCapabilities", {})
                    if not isinstance(capabilities, dict):
                        raise ValueError("Invalid ACP agent capabilities")
                    parameters = session_parameters(self.config, lifetime_socket)
                    if self.resume_id:
                        self.loading = True
                        try:
                            if not capabilities.get("loadSession"):
                                raise ValueError(
                                    "This adapter cannot resume saved conversations"
                                )
                            await self.call(
                                "session/load",
                                {**parameters, "sessionId": self.resume_id},
                            )
                        except Exception as exc:
                            # A local transcript can outlive the adapter's session.
                            # Never silently give a fresh agent the old chat's identity.
                            self.resume_error = str(exc) or "Session loading timed out"
                            self.error = (
                                "Couldn’t resume this conversation. "
                                "Your transcript is saved. Start a new conversation "
                                "to continue."
                            )
                            raise
                        finally:
                            self.loading = False
                        self.session_id = self.resume_id
                    else:
                        session = await self.call("session/new", parameters)
                        if (
                            not isinstance(session.get("sessionId"), str)
                            or not session["sessionId"]
                        ):
                            raise ValueError("Invalid ACP session ID")
                        self.session_id = session["sessionId"]
                        # Only a fresh agent session takes the server's mode;
                        # selected_config refuses to resume across modes.
                        self.unrestricted = self.config.unrestricted
                if self.config.model and self.config.agent in {"codex", "opencode"}:
                    async with asyncio.timeout(30):
                        await self.call(
                            "session/set_model",
                            {
                                "sessionId": self.session_id,
                                "modelId": self.config.model,
                            },
                        )
                self.changed()
                if dropped := self.config.dropped_libraries:
                    it = "it" if len(dropped) == 1 else "them"
                    self.publish(
                        {
                            "method": "clauz3/notice",
                            "params": {
                                "text": f"{', '.join(dropped)} "
                                + ("isn't" if len(dropped) == 1 else "aren't")
                                + f" installed in this project, so this conversation "
                                f"starts without {it}. Install from Libraries to use "
                                f"{it} again."
                            },
                        },
                        retain=False,
                    )
                for problem in self.config.library_problems:
                    self.publish(
                        {"method": "clauz3/notice", "params": {"text": problem}},
                        retain=False,
                    )
                if self.config.prompt:
                    self.submit(self.config.prompt)
                # A message queued during startup runs now; a restored
                # mailbox stays held until the operator releases it.
                self.advance()
                self.tasks.append(asyncio.create_task(self.dispatch()))
            except Exception as exc:
                self.error = self.error or (
                    str(exc) or "Agent startup timed out. Check agent authentication."
                )
                await self.close()
            finally:
                if read_fd != -1:
                    os.close(read_fd)

    def arm_workspace_edit(self) -> Path | None:
        """Set up a workspace-edit conversation exactly as clauz3 start does.

        Refuses an agent without the tier, a runtime inside the project and a
        bridge without the workspace's protected-path snapshot (a
        workspace-edit server hands it to every bridge it issues); a resume
        first refuses protected changes made since the conversation started.
        For Claude, runs the same tool-surface probe against the binary
        the adapter will run, with the CLI's flags (the live session gets the
        same flags through the pinned adapter's forwarding of its options,
        which the probe cannot observe). Returns that binary for Claude.
        """
        from clauz3.sessions.launcher import (
            AGENT_ENV,
            WORKSPACE_EDIT_MIN_ADAPTER_CLAUDE_VERSION,
            WORKSPACE_EDIT_MIN_CLAUDE_VERSION,
            StartError,
            _check_claude_version,
            _check_runtime_outside,
            _claude_command,
            outside_path,
            pi_agent_dir,
        )
        from clauz3.sessions.launcher import (
            SESSION_TOOLS as CLAUDE_SESSION_TOOLS,
        )
        from clauz3.sessions.protected import (
            Snapshot,
            changes,
            editor_rules,
        )
        from clauz3.sessions.workspace_edit import (
            CLAUDE_EDIT_TOOLS,
            adapter_claude_binary,
            check_claude_tools,
            claude_deny_rules,
        )

        if "--protected-snapshot" not in self.config.bridge:
            # Only a workspace-edit server arms every bridge it issues.
            raise ValueError(
                "Workspace edit needs this workspace to be started with "
                "--workspace-edit, so every conversation's runs are checked."
            )
        agent = self.config.agent
        providers.check_workspace_edit(agent, self.config.unrestricted)
        project = Path(self.config.cwd).resolve()
        # This service, the agent and its bridge look programs (git, node) up
        # outside the project only. Intentionally process-wide: the service's
        # own git lookups for snapshots need it too.
        os.environ["PATH"] = outside_path(project, os.environ.get("PATH", ""))
        extra = tuple(self.config.protected_extra)
        binary = (
            adapter_claude_binary(self.config.command[0]) if agent == "claude" else None
        )
        try:
            _check_runtime_outside(
                project,
                [
                    self.config.command[0],
                    self.config.command[-1],
                    *([str(binary)] if binary else []),
                    *(
                        [node]
                        if agent == "pi" and (node := shutil.which("node"))
                        else []
                    ),
                    *([pi_agent_dir()] if agent == "pi" else []),
                ],
            )
        except StartError as exc:
            raise ValueError(str(exc)) from exc
        if self.protected_snapshot is not None:
            try:
                original = Snapshot.from_json(self.protected_snapshot)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(
                    "This conversation's protected-path snapshot is damaged; "
                    "start a new conversation."
                ) from exc
        if self.protected_snapshot is not None and (found := changes(original)):
            raise ValueError(
                "Protected paths changed since this conversation started: "
                + ", ".join(found[:10])
                + ". Review them and start a new conversation."
            )
        # The workspace's snapshot, the one every bridge here enforces.
        bridge = self.config.bridge
        snapshot_file = Path(bridge[bridge.index("--protected-snapshot") + 1])
        snapshot = Snapshot.from_json(snapshot_file.read_text())
        if found := changes(snapshot):
            raise ValueError(
                "Protected paths changed since this workspace started: "
                + ", ".join(found[:10])
                + ". Review them and restart clauz3 ui."
            )
        if self.protected_snapshot is None:
            self.protected_snapshot = snapshot.to_json()
        runner_env = {**self.config.runner_env, "PYTHONDONTWRITEBYTECODE": "1"}
        rules = editor_rules(project, extra, snapshot)
        if agent == "claude":
            # The exact deny rules the probe checks and the session gets.
            rules["claudeDeny"] = claude_deny_rules(project, extra)
        self.config = self.config.model_copy(
            update={"runner_env": runner_env, "workspace_edit": rules}
        )
        if binary is not None:
            # The adapter's bundled binary is checked in CI at a lower floor;
            # an operator's own CLAUDE_CODE_EXECUTABLE needs the CLI's.
            required = (
                WORKSPACE_EDIT_MIN_CLAUDE_VERSION
                if os.environ.get("CLAUDE_CODE_EXECUTABLE")
                else WORKSPACE_EDIT_MIN_ADAPTER_CLAUDE_VERSION
            )
            try:
                # Never with this service's own environment: it holds the
                # signing key and the decision token.
                _check_claude_version(
                    str(binary), required, {**agent_environment(), **AGENT_ENV}
                )
            except StartError as exc:
                raise ValueError(str(exc)) from exc
            command = _claude_command(
                str(binary),
                cwd=project,
                roots=[],
                env=runner_env,
                model=None,
                prompt=None,
                unrestricted=False,
                workspace_edit_deny=rules["claudeDeny"],
                bridge=self.config.bridge,
            )
            check_claude_tools(
                command,
                cwd=project,
                env={**agent_environment(), **runner_env, **AGENT_ENV},
                expected=[*CLAUDE_EDIT_TOOLS, *CLAUDE_SESSION_TOOLS],
            )
        return binary

    def active(self) -> bool:
        """Whether a turn or any of its runs is still going."""
        return self.busy or any(
            r.get("phase") not in TERMINAL_PHASES for r in self.runs()
        )

    @staticmethod
    def check_text(text: str) -> None:
        """Refuse a prompt that could never run, before it is queued.

        >>> Conversation.check_text("Summarise my inbox")
        >>> Conversation.check_text("  /compact")
        Traceback (most recent call last):
        ...
        ValueError: Agent slash commands are disabled in this workspace
        """
        if not text.strip() or len(text) > 20_000:
            raise ValueError("Enter a prompt of 1–20,000 characters")
        if text.lstrip().startswith("/"):
            raise ValueError("Agent slash commands are disabled in this workspace")

    def user_message(self, item: dict[str, str], turn: int) -> dict[str, Any]:
        return {
            "method": "clauz3/user",
            "params": {"text": item["text"], "turn": turn, "id": item["id"]},
        }

    def submit(self, text: str) -> Queued:
        """Put ``text`` in the mailbox; it runs as a turn of its own.

        Returns the message's ``id`` and ``position``: 0 when it started as the
        turn at once, otherwise its 1-based place in the mailbox. Refuses text
        that could never run (a slash command, or one past the history limit).
        """
        if self.ended:
            raise ValueError("Agent is not ready")
        self.check_text(text)
        if self.history_limited:
            raise ValueError(HISTORY_NOTICE)
        if len(self.queue) >= MAX_QUEUE:
            raise ValueError(
                f"{MAX_QUEUE} messages are already queued; wait for one to run"
            )
        item = {"id": uuid4().hex, "text": text}
        self.check_budget([*self.queue, item])
        self.queue.append(item)
        self.held = False
        self.advance()
        position = self.queue.index(item) + 1 if item in self.queue else 0
        if position:
            self.changed()
        return {"id": item["id"], "position": position}

    def check_budget(self, queue: list[dict[str, str]]) -> None:
        """Refuse a queue whose messages would not all fit in the transcript."""
        waiting = sum(
            len(json.dumps(self.user_message(i, self.turn + 1)).encode()) for i in queue
        )
        if self.history_bytes + waiting > MAX_HISTORY:
            raise ValueError(
                "The queued messages would not fit in this conversation's "
                "transcript storage; shorten or cancel some first"
            )

    def resume_queue(self) -> None:
        """Release a held mailbox so its next message runs."""
        self.held = False
        self.changed()
        self.advance()

    def queued(self, identifier: str) -> dict[str, str]:
        for item in self.queue:
            if item["id"] == identifier:
                return item
        raise ValueError("That message is no longer queued")

    def cancel_queued(self, identifier: str) -> None:
        self.queue.remove(self.queued(identifier))
        self.changed()

    def edit_queued(self, identifier: str, text: str) -> None:
        self.check_text(text)
        item = self.queued(identifier)
        self.check_budget([{**i, "text": text} if i is item else i for i in self.queue])
        item["text"] = text
        self.changed()

    def clear_queue(self) -> int:
        """Drop every queued message; returns how many there were."""
        count = len(self.queue)
        self.queue.clear()
        self.changed()
        return count

    def advance(self) -> None:
        """Take the next queued message as a turn, once nothing is running."""
        if (
            not self.queue
            or self.held
            or not self.session_id
            or self.ended
            or self.history_limited
            or self.active()
            or self.waiting()
        ):
            return
        item = self.queue[0]
        message = self.user_message(item, self.turn + 1)
        if self.history_bytes + len(json.dumps(message).encode()) > MAX_HISTORY:
            # Output since it was queued filled the transcript; keep it queued.
            self.history_limited = True
            self.changed()
            return
        self.publish(message)
        self.queue.pop(0)
        self.turn += 1
        self.saw_turn_output = False
        self.bridge_calls.clear()
        self.busy = True
        self.changed()
        self.tasks.append(asyncio.create_task(self.prompt(item["text"])))

    async def dispatch(self) -> None:
        # Runs can outlive their turn (an approval decided later, say), and
        # finish without an event, so the mailbox checks them on a timer.
        while True:
            await asyncio.sleep(0.5)
            self.advance()

    async def prompt(self, text: str) -> None:
        if self.config.agent == "opencode" and self.turn == 1:
            from clauz3.sessions.launcher import SESSION_INSTRUCTIONS

            text = SESSION_INSTRUCTIONS + "\nUser request:\n" + text
        note = (
            "[clauz3] Your Clauz3 libraries changed: "
            + "; ".join(self.library_changes)
            + ". Call the tools tool again before writing programs; earlier tool "
            "listings are out of date."
            if self.library_changes
            else ""
        )
        self.library_changes = []
        try:
            result = await self.call(
                "session/prompt",
                {
                    "sessionId": self.session_id,
                    "prompt": [
                        {"type": "text", "text": f"{note}\n\n{text}" if note else text}
                    ],
                },
            )
            if self.config.agent != "claude" and not self.saw_turn_output:
                # A silent agent is misconfigured; the rest would fail too.
                self.held = True
                self.publish(
                    {
                        "method": "clauz3/notice",
                        "params": {
                            "text": (
                                "The agent returned no response. Check its "
                                "authentication and model selection; use --model "
                                "to select an available model."
                            )
                        },
                    }
                )
            self.publish({"method": "clauz3/turn_end", "params": result})
        except (OSError, ValueError) as exc:
            self.error = str(exc)
            # Fail closed: the rest of the mailbox waits for the operator.
            self.held = True
        finally:
            self.busy = False
            self.changed()
            self.advance()

    async def close(self) -> None:
        async with self.close_lock:
            if not self.closed:
                await self._close()

    async def _close(self) -> None:
        # Stop ends this conversation. Killing the MCP bridge also closes each
        # runner's lifetime pipe, stopping workers in their own process groups.
        self.ended = True
        self.busy = False
        for bridge in tuple(self.bridges):
            bridge.close()
        if self.lifetime_server is not None:
            self.lifetime_server.close()
            await self.lifetime_server.wait_closed()
            self.lifetime_server = None
        if self.lifetime is not None:
            os.close(self.lifetime)
            self.lifetime = None
        if self.process is not None and self.process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
            await self.process.wait()
        if self.lifetime_directory is not None:
            self.lifetime_directory.cleanup()
            self.lifetime_directory = None
        for future in self.pending.values():
            if not future.done():
                future.set_exception(ValueError("Conversation stopped"))
        for task in self.tasks:
            if task is not asyncio.current_task() and not task.done():
                task.cancel()
        await asyncio.gather(
            *(t for t in self.tasks if t is not asyncio.current_task()),
            return_exceptions=True,
        )
        self.closed = True
        self.changed()


def render_workspace() -> str:
    from clauz3.approvals.workspace import profile_component

    return (
        (Path(__file__).parent / "web" / "index.html")
        .read_text()
        .replace("<!-- APPROVALS -->", profile_component())
    )


class Session:
    """One conversation in the registry, under the key a front end chose.

    The key is opaque: a browser, ``slack:T/C/thread`` and so on. The
    conversation is replaced by New; the session, and the bridge event queues
    following it, stay.
    """

    def __init__(self, key: str, conversation: Conversation) -> None:
        self.key = key
        self.conversation = conversation
        # True while New closes this session's conversation for the next.
        self.replacing = False
        # One event queue per bridge host following this session.
        self.events: list[asyncio.Queue[dict[str, Any]]] = []


class SessionManager:
    """The session server's live conversations and the state around them.

    A server holds one conversation per session key in ``sessions``. The
    browser's is ``DEFAULT_SESSION``; chat bridges open others by key. All of
    them share one workspace: its project lease, conversation store, library
    manager and the approval service's library selection, which the browser's
    conversation sets. At most one browser tab is attached to the default
    session. ``install_chat`` serves this state over HTTP and the websocket;
    the manager owns it so that the state is explicit.

    Until sessions have their own workspaces, they take turns: a session's
    mailbox waits while another session's turn or run is going, so runs (and
    their approval requests) never interleave. ``config.max_sessions`` caps
    the agent processes running at once.

    >>> import tempfile
    >>> from fastapi import FastAPI
    >>> temporary = tempfile.TemporaryDirectory()
    >>> state = Path(temporary.name)
    >>> config = ChatConfig(
    ...     command=["agent"], cwd=str(state), bridge=[], runner_env={},
    ...     status_file=str(state / "runs.json"),
    ... )
    >>> sessions = SessionManager(FastAPI(), config)
    >>> sessions.conversation.closed, sessions.attached_tab is None
    (False, True)
    >>> sessions.switching, sessions.replacing, sessions.libraries is None
    (False, False, True)
    >>> list(sessions.sessions)
    ['browser']
    >>> other = sessions.status_file("slack:T1/C1")
    >>> other != sessions.status_file(DEFAULT_SESSION) == config.status_file
    True
    >>> temporary.cleanup()
    """

    def __init__(
        self,
        app: FastAPI,
        config: ChatConfig,
        activate_libraries: Callable[[list[Path], bool], None] | None = None,
        activate_workspace: Callable[[Path, bool], dict[str, str]] | None = None,
        *,
        list_approval_requests: Callable[[], list[dict[str, Any]]] | None = None,
        decide_approval_request: DecideRequest | None = None,
    ) -> None:
        self.app = app
        self.config = config.model_copy(update={"cwd": str(Path(config.cwd).resolve())})
        self.activate_libraries = activate_libraries
        self.activate_workspace = activate_workspace
        self.list_approval_requests = list_approval_requests
        self.decide_approval_request = decide_approval_request
        self.store = ConversationStore(
            Path(self.config.history_file)
            if self.config.history_file
            else Path(self.config.status_file).with_name("conversations.sqlite"),
            self.config.cwd,
        )
        self.launch_project = self.config.cwd
        self.launch_bridge = self.config.bridge.copy()
        # Workspace edit: the launch project's protected-path snapshot, handed
        # to every bridge this service issues there.
        self.launch_edit = self.config.workspace_edit_available
        self.launch_workspace_edit = self.config.workspace_edit
        self.protected_file: str | None = None
        if "--protected-snapshot" in self.launch_bridge:
            index = self.launch_bridge.index("--protected-snapshot")
            self.protected_file = self.launch_bridge[index + 1]
        self.protected_directory: tempfile.TemporaryDirectory[str] | None = None
        self.workspaces = Workspaces(self.store.path.parent)
        self.leases = ExitStack()
        # True while a tab switches workspace.
        self.switching = False
        # The one browser tab attached to the conversation; another tab may take over.
        self.attached_tab: WebSocket | None = None
        self.libraries = (
            WorkspaceLibraries(
                Path(self.config.cwd),
                self.store.path.parent
                / "workspaces"
                / hashlib.sha256(self.config.cwd.encode()).hexdigest(),
                self.config.libraries,
            )
            if self.config.manage_libraries
            else None
        )
        self.bridge_tasks: list[asyncio.Task[None]] = []
        # The library selection the approval service authorizes, as config
        # fields for conversations in other sessions (set by selected_config).
        self.shared: dict[str, Any] = {}
        # The authorized roots behind ``shared``; None until the manager first
        # authorizes (the service then has the launch selection).
        self.roots: list[Path] | None = None
        # No conversation writes or status-file resets before the project lease.
        default = Session(DEFAULT_SESSION, Conversation(self.config))
        self.sessions = {DEFAULT_SESSION: default}
        self.attach(default, default.conversation)  # Unpersisted until open().

    @property
    def default(self) -> Session:
        return self.sessions[DEFAULT_SESSION]

    @property
    def conversation(self) -> Conversation:
        """The browser's conversation."""
        return self.default.conversation

    @property
    def replacing(self) -> bool:
        """True while the browser's New/Select closes one conversation for
        the next."""
        return self.default.replacing

    @replacing.setter
    def replacing(self, value: bool) -> None:
        self.default.replacing = value

    @property
    def bridge_events(self) -> list[asyncio.Queue[dict[str, Any]]]:
        """One event queue per running chat bridge, following the browser's
        session (see clauz3.sessions.bridges)."""
        return self.default.events

    def selected_config(
        self,
        saved: dict[str, Any] | None,
        domains: list[str] | None = None,
        *,
        agent: str | None = None,
        accept_changes: bool = False,
        pause: bool = False,
        adapter: str | None = None,
        workspace_edit: bool | None = None,
    ) -> ChatConfig:
        """Build the config for a new or saved conversation.

        ``adapter`` is the Claude adapter check already run off the event loop
        by ``adapter_check``; ``None`` checks here, before the UI is serving.
        """
        selected_agent = (
            saved["state"].get("agent", "claude")
            if saved
            else agent or self.config.agent
        )
        # A saved chat keeps its tier; a new one takes the request, else the
        # server's default.
        edit = (
            bool(saved["state"].get("workspaceEdit"))
            if saved
            else self.config.workspace_edit is not None and self.edit_available()
            if workspace_edit is None
            else workspace_edit
        )
        base = self.config.model_copy(
            # The tier only: its rules are computed when the agent starts,
            # off the event loop (Conversation.arm_workspace_edit).
            update={"workspace_edit": {} if edit else None}
        )
        if saved:
            base = base.model_copy(
                update={
                    "agent": selected_agent,
                    "model": saved["state"].get("requestedModel"),
                    "approvals_paused": bool(saved["state"].get("approvalsPaused")),
                    "libraries": saved["state"].get("libraries", self.config.libraries),
                    "library_fingerprint": saved["state"].get("libraryFingerprint", ""),
                }
            )
        try:
            if (
                saved
                and saved["state"].get("unrestricted")
                and not self.config.unrestricted
            ):
                raise ValueError(
                    "This conversation requires --unrestricted; restart "
                    "with that flag or start a new conversation."
                )
            if (
                saved
                and not saved["state"].get("unrestricted")
                and self.config.unrestricted
            ):
                # Symmetric: never resume a restricted chat under unrestricted
                # agent tools, and never relabel it (a missing key is restricted).
                raise ValueError(
                    "This conversation was started in restricted mode; restart "
                    "without --unrestricted, or start a new conversation."
                )
            providers.check_mode(
                selected_agent, self.config.unrestricted, browser_ui=True
            )
            if edit:
                providers.check_workspace_edit(
                    selected_agent,
                    self.config.unrestricted,
                    server=self.edit_available(),
                )
            if selected_agent != self.config.agent:
                if not self.config.select_provider:
                    raise ValueError("Provider switching is unavailable")
                command = providers.command(selected_agent)
                providers.check_runtime(
                    selected_agent, command, self.config.unrestricted
                )
                if selected_agent == "claude":
                    if adapter is None:
                        check_adapter(command[0])
                    elif adapter:
                        raise ValueError(adapter)
                base = base.model_copy(
                    update={
                        "agent": selected_agent,
                        "command": command,
                        "model": base.model if saved else None,
                    }
                )
            if saved:
                base = base.model_copy(
                    update={"model": saved["state"].get("requestedModel")}
                )
        except (OSError, ValueError) as exc:
            if not saved:
                raise
            return base.model_copy(
                update={
                    "agent": selected_agent,
                    "startup_error": str(exc),
                    "prompt": None,
                }
            )
        if self.libraries is None:
            return base.model_copy(update={"prompt": None}) if saved else base
        state = saved["state"] if saved else {}
        paused = pause or bool(state.get("approvalsPaused"))
        previous = state.get("libraryFingerprint")
        dropped: list[str] = []
        try:
            if domains is None:
                if saved is None:
                    dropped = self.libraries.prune()
                domains = (
                    state.get("libraries", self.config.libraries)
                    if saved
                    else self.libraries.selected
                )
            if saved and not accept_changes and not self.unchanged(domains, previous):
                self.authorize([], False, {"startup_error": NO_SHARED_LIBRARIES})
                return base.model_copy(
                    update={
                        "libraries": domains,
                        "startup_error": LIBRARIES_CHANGED,
                        "libraries_changed": True,
                        "library_fingerprint": previous or "",
                        "approvals_paused": paused,
                        "prompt": None,
                    }
                )
            roots = self.libraries.roots(domains)
            fingerprint = self.libraries.fingerprint(domains)
            bridge = [
                sys.executable,
                "-P",
                "-m",
                "clauz3.sessions.tools",
                self.config.cwd,
                *map(str, roots),
            ]
            if "--skills-snapshot" in self.config.bridge:
                index = self.config.bridge.index("--skills-snapshot")
                bridge += self.config.bridge[index : index + 2]
            bridge += self.protected_flag()
            if not self.authorize(
                roots,
                paused,
                {
                    "libraries": sorted(domains),
                    "library_fingerprint": fingerprint,
                    "approvals_paused": paused,
                    "bridge": bridge,
                },
            ):
                return base.model_copy(
                    update={
                        "libraries": sorted(domains),
                        "library_fingerprint": fingerprint,
                        "approvals_paused": paused,
                        "startup_error": SESSIONS_HOLD_LIBRARIES,
                        "prompt": None,
                    }
                )
            return base.model_copy(
                update={
                    "libraries": sorted(domains),
                    "library_fingerprint": fingerprint,
                    "approvals_paused": paused,
                    "dropped_libraries": dropped,
                    "library_problems": list(
                        library_problems(self.libraries.project, domains).values()
                    ),
                    "bridge": bridge,
                    "prompt": None if saved else self.config.prompt,
                }
            )
        except (OSError, ValueError) as exc:
            self.authorize([], False, {"startup_error": NO_SHARED_LIBRARIES})
            return base.model_copy(
                update={
                    "libraries": domains or [],
                    "startup_error": str(exc),
                    "library_fingerprint": previous or "",
                    "approvals_paused": paused,
                    "prompt": None,
                }
            )

    def edit_available(self) -> bool:
        """Whether this workspace offers workspace edit: the server's flag, in
        the project it was started in."""
        return self.launch_edit and self.config.cwd == self.launch_project

    def protected_flag(self) -> list[str]:
        """The bridge flag that arms every conversation's runs in the launch
        project of a workspace-edit server."""
        if self.protected_file is None or not self.edit_available():
            return []
        return ["--protected-snapshot", self.protected_file]

    def check_baseline(self) -> None:
        """Refuse if protected paths changed since the current baseline."""
        from clauz3.sessions.protected import Snapshot, changes

        if self.protected_file is None or not self.edit_available():
            return
        if found := changes(Snapshot.from_json(Path(self.protected_file).read_text())):
            raise ValueError(
                "Protected paths changed since this workspace's protected-path "
                "baseline: " + ", ".join(found[:10]) + ". Review them and restart "
                "clauz3 ui before changing libraries."
            )

    def rebaseline(self) -> None:
        """Take a new snapshot after the operator changed libraries.

        New bridges get it; a conversation armed before keeps its snapshot,
        so its next run is refused and it must be restarted.
        """
        from clauz3.sessions.protected import Snapshot, changes, take_snapshot

        if self.protected_file is None or not self.edit_available():
            return
        if self.protected_directory is None:
            self.protected_directory = tempfile.TemporaryDirectory(
                prefix="clauz3-protected-"
            )
        # Only the library change itself is adopted: anything else that
        # changed since the last baseline keeps it.
        previous = Snapshot.from_json(Path(self.protected_file).read_text())
        stray = [
            change
            for change in changes(previous)
            if change.split(": ", 1)[-1].split("/", 1)[0]
            not in {".clauz3", "cz3tools", "tools"}
        ]
        if stray:
            raise ValueError(
                "Protected paths outside the libraries changed during the "
                "library change: " + ", ".join(stray[:10]) + ". The baseline "
                "was kept; review them and restart clauz3 ui."
            )
        snapshot = take_snapshot(
            Path(self.config.cwd), tuple(self.config.protected_extra)
        )
        path = Path(self.protected_directory.name) / f"{uuid4().hex}.json"
        path.write_text(snapshot.to_json())
        path.chmod(0o600)
        self.protected_file = str(path)
        # Bridges handed to other sessions use the new baseline too.
        bridge = self.shared.get("bridge")
        if isinstance(bridge, list) and "--protected-snapshot" in bridge:
            bridge = list(bridge)
            bridge[bridge.index("--protected-snapshot") + 1] = self.protected_file
            self.shared = {**self.shared, "bridge": bridge}

    async def adapter_check(self, agent: str) -> str | None:
        """Check the Claude adapter in a thread before switching to it."""
        if (
            agent != "claude"
            or agent == self.config.agent
            or not self.config.select_provider
        ):
            return None
        executable = shutil.which(providers.provider(agent).executable)
        if executable is None:
            return None  # selected_config reports the missing runtime.
        return await asyncio.to_thread(adapter_problem, executable)

    def unchanged(self, domains: list[str], fingerprint: str | None) -> bool:
        """Whether every library is still installed with the recorded files."""
        assert self.libraries is not None
        installed = self.libraries.installed()
        return all(d in installed for d in domains) and (
            not fingerprint or self.libraries.fingerprint(domains) == fingerprint
        )

    def authorize(
        self, roots: list[Path], paused: bool, shared: dict[str, Any]
    ) -> bool:
        """Set the approval service's library selection; other sessions'
        new conversations take ``shared``.

        While another session's agent runs, the selection never changes under
        it. The browser's pre-checks (``check_libraries``) refuse such a
        change first; this is the backstop. It returns False when it declines,
        and the browser's conversation then carries an error instead of
        starting with roots the service does not authorize. A pause still
        applies: it only makes approvals stricter.
        """
        same = all(
            shared.get(field) == self.shared.get(field)
            for field in ("libraries", "library_fingerprint", "bridge", "startup_error")
        )
        others = self.running_others()
        if others and not same:
            # Roots are unknown until the manager first authorized some; the
            # browser's pre-checks refuse every change until then.
            if (
                paused
                and not self.shared.get("approvals_paused")
                and self.roots is not None
            ):
                if self.activate_libraries:
                    self.activate_libraries(self.roots, True)
                self.shared = {**self.shared, "approvals_paused": True}
            return False
        if others and self.shared.get("approvals_paused"):
            # While others run, the pause only gets stricter.
            paused = True
            shared = {**shared, "approvals_paused": True}
        if self.activate_libraries:
            self.activate_libraries(roots, paused)
        self.roots, self.shared = roots, shared
        # Sessions opened but not started take the new selection when they do.
        for key, session in self.sessions.items():
            conversation = session.conversation
            if (
                key != DEFAULT_SESSION
                and conversation.process is None
                and not conversation.ended
                and not conversation.lock.locked()
            ):
                conversation.config = self.session_config(key)
        return True

    def activate_project(self, project: Path, reset: bool) -> dict[str, str]:
        """Point the approval service at ``project``: it authorizes no
        libraries there until the browser's conversation selects them."""
        assert self.activate_workspace is not None
        environment = self.activate_workspace(project, reset)
        self.roots, self.shared = [], {"startup_error": NO_SHARED_LIBRARIES}
        return environment

    @staticmethod
    def running(conversation: Conversation) -> bool:
        """Whether the conversation's agent process is starting or running."""
        return not conversation.closed and (
            conversation.process is not None or conversation.lock.locked()
        )

    def running_others(self) -> list[str]:
        """The keys of other sessions whose agent is starting or running."""
        return [
            key
            for key, session in self.sessions.items()
            if key != DEFAULT_SESSION and self.running(session.conversation)
        ]

    def admission(self, conversation: Conversation) -> str:
        """Why ``conversation`` may not start its agent now, or ""."""
        if conversation is not self.conversation and (self.switching or self.replacing):
            return (
                "The browser is switching workspace or conversation; start a "
                "new conversation after it"
            )
        if (
            self.libraries is not None
            and self.libraries.busy
            and conversation is not self.conversation
        ):
            return (
                "A library operation is in progress; start a new conversation after it"
            )
        running = sum(
            1
            for session in self.sessions.values()
            if session.conversation is not conversation
            and self.running(session.conversation)
        )
        if running >= self.config.max_sessions:
            return (
                f"This server already runs {running} agent "
                f"session{'' if running == 1 else 's'}, its limit. "
                "Stop one and start a new conversation, or restart clauz3 ui "
                "with a higher --max-sessions."
            )
        return ""

    def waiting(self, conversation: Conversation) -> str:
        """The key of another session whose turn or run holds
        ``conversation``'s mailbox back, or "": sessions share the workspace,
        so they take turns."""
        others = [
            session
            for session in self.sessions.values()
            if session.conversation is not conversation
            and not session.conversation.closed
        ]
        # A running turn needs no status file read.
        for session in others:
            if session.conversation.busy:
                return session.key
        for session in others:
            if session.conversation.active():
                return session.key
        return ""

    def check_alone(self, action: str) -> None:
        """Refuse a workspace-wide change while another session's agent runs."""
        if running := self.running_others():
            raise ValueError(
                f"Stop the other sessions ({', '.join(running)}) before {action}"
            )

    def check_libraries(self, domains: list[str], fingerprint: str | None) -> None:
        """Refuse to authorize other libraries, or other files of them, while
        another session runs with the current ones: the approval service
        authorizes one selection. ``fingerprint`` is the files the
        conversation would use; ``None`` means the current ones."""
        if self.libraries is None or not (running := self.running_others()):
            return
        current = self.shared.get("library_fingerprint")
        if sorted(domains) != self.shared.get("libraries") or (
            fingerprint and fingerprint != current
        ):
            raise ValueError(
                f"Other sessions ({', '.join(running)}) use this workspace's "
                "current libraries; stop them before changing libraries"
            )

    def check_unclaimed(self, identifier: str) -> None:
        """Refuse to open a conversation that another session holds open."""
        for key, session in self.sessions.items():
            if (
                key != DEFAULT_SESSION
                and session.conversation.identifier == identifier
                and not session.conversation.closed
            ):
                raise ValueError(f"That conversation is open in session {key}")

    def status_file(self, key: str) -> str:
        """The run-status file of the session ``key``. The browser's is the
        configured one; other sessions' runs never write or reset it."""
        if key == DEFAULT_SESSION:
            return self.config.status_file
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return str(Path(self.config.status_file).with_name(f"runs-{digest}.json"))

    def session_config(self, key: str) -> ChatConfig:
        """The config for a new conversation in a session other than the
        browser's: the libraries the approval service currently authorizes."""
        return self.config.model_copy(
            update={
                **self.shared,
                "prompt": None,
                "status_file": self.status_file(key),
                # The server's default tier, where it is offered.
                "workspace_edit": self.config.workspace_edit
                if self.edit_available()
                else None,
            }
        )

    def session(self, key: str) -> Session:
        """The session ``key``, opened with a fresh conversation if it is new.

        Opening never starts the agent; the cap applies when it starts.
        """
        if key not in self.sessions:
            if self.switching:
                raise ValueError(
                    "The workspace is switching; open the session after it"
                )
            if not key.strip() or len(key) > MAX_SESSION_KEY:
                raise ValueError(f"A session key has 1–{MAX_SESSION_KEY} characters")
            self.reset_status(key)
            session = Session(
                key, Conversation(self.session_config(key), self.store, None)
            )
            self.sessions[key] = session
            self.attach(session, session.conversation)
        return self.sessions[key]

    def attach(self, session: Session, conversation: Conversation) -> None:
        """Make ``conversation`` the session's live one."""
        session.conversation = conversation
        conversation.observers.update(session.events)
        conversation.admission = partial(self.admission, conversation)
        conversation.waiting = partial(self.waiting, conversation)

    def observe(self, conversation: Conversation) -> None:
        conversation.observers.update(self.bridge_events)

    def reset_status(self, key: str = DEFAULT_SESSION) -> None:
        """Remove a session's status file before a new conversation starts
        writing it."""
        Path(self.status_file(key)).unlink(missing_ok=True)

    def install(self, conversation: Conversation, key: str = DEFAULT_SESSION) -> None:
        """Make ``conversation`` the live one of session ``key``: bridges
        observe it, and for the browser's ``app.state.conversation`` names it."""
        self.attach(self.sessions[key], conversation)
        if key == DEFAULT_SESSION:
            self.app.state.conversation = conversation

    async def new_conversation_for_bridge(self, key: str = DEFAULT_SESSION) -> None:
        """A bridge's New: the same guards as the browser's New button.

        An attached tab owns the browser session's replace path (its queue and
        startup task), so the bridge is refused rather than swap the
        conversation underneath it.
        """
        session = self.sessions[key]
        if key == DEFAULT_SESSION and self.attached_tab is not None:
            raise ValueError(
                "This workspace is open in a browser tab; start a new "
                "conversation there"
            )
        if (
            self.switching
            or session.replacing
            or (self.libraries and self.libraries.busy)
        ):
            raise ValueError("Wait for the workspace or library operation to finish")
        if session.conversation.lock.locked():
            raise ValueError("Wait for agent startup to finish")
        if session.conversation.active():
            raise ValueError("Wait for the action to finish or stop it first")
        if key == DEFAULT_SESSION and self.libraries is not None:
            self.check_libraries(self.libraries.usable(self.libraries.selected), None)
        session.replacing = True
        try:
            await session.conversation.close()
            self.reset_status(key)
            config = (
                self.selected_config(None).model_copy(update={"prompt": None})
                if key == DEFAULT_SESSION
                else self.session_config(key)
            )
            self.install(Conversation(config, self.store, None), key)
        finally:
            session.replacing = False
        await session.conversation.start()
        if session.conversation.error:
            raise ValueError(session.conversation.error)

    def bridge_host(
        self,
        list_requests: Callable[[], list[dict[str, Any]]],
        decide: DecideRequest,
        key: str = DEFAULT_SESSION,
        hosts: dict[str, BridgeHost] | None = None,
    ) -> BridgeHost:
        """A bridge's host for session ``key``, always pointing at its live
        conversation. ``hosts`` holds the bridge's hosts by key, so
        ``session(key)`` returns the same host each time."""
        family: dict[str, BridgeHost] = {} if hosts is None else hosts

        def open_session(other: str) -> BridgeHost:
            if other not in family:
                session = self.session(other)
                host = self.bridge_host(list_requests, decide, other, family)
                session.events.append(host.events)
                session.conversation.observers.add(host.events)
            return family[other]

        host = BridgeHost(
            conversation=lambda: self.sessions[key].conversation,
            start_conversation=lambda: self.sessions[key].conversation.start(),
            new_conversation=partial(self.new_conversation_for_bridge, key),
            list_requests=list_requests,
            decide=decide,
            key=key,
            open_session=open_session,
        )
        family[key] = host
        return host

    async def run_attached(
        self,
        name: str,
        factory: BridgeFactory,
        host: BridgeHost,
        hosts: dict[str, BridgeHost] | None = None,
    ) -> None:
        try:
            await run_bridge(name, factory, host)
        finally:
            # A bridge that stopped (or crashed) no longer drains its queues,
            # so stop feeding them, in every session it opened.
            family = hosts or {host.key: host}
            queues = [h.events for h in family.values()]
            for session in self.sessions.values():
                for events in queues:
                    if events in session.events:
                        session.events.remove(events)
                    session.conversation.observers.discard(events)
            # Nothing can reach the sessions it opened any more, and the
            # browser can't stop them, so they stop with it rather than hold
            # a slot under the cap and block workspace changes.
            orphans = [
                key
                for key in family
                if key != DEFAULT_SESSION and not self.sessions[key].events
            ]
            await self.close_sessions(orphans)
            for key in orphans:
                del self.sessions[key]
                self.reset_status(key)

    def start_bridges(self) -> list[asyncio.Task[None]]:
        names = enabled_bridge_names()
        if not names:
            return []
        list_requests = self.list_approval_requests
        decide = self.decide_approval_request
        if list_requests is None or decide is None:
            logger.warning("Chat bridges need the approval service; none started")
            return []
        tasks = []
        for name, factory in bridge_factories(names).items():
            hosts: dict[str, BridgeHost] = {}
            host = self.bridge_host(list_requests, decide, hosts=hosts)
            self.bridge_events.append(host.events)
            tasks.append(
                asyncio.create_task(self.run_attached(name, factory, host, hosts))
            )
        self.observe(self.conversation)
        return tasks

    async def close_sessions(self, keys: Iterable[str]) -> None:
        await asyncio.gather(*(self.sessions[key].conversation.close() for key in keys))

    async def close_others(self) -> None:
        """Close every other session's conversation; a bridge's New starts a
        fresh one in the current workspace."""
        await self.close_sessions(k for k in self.sessions if k != DEFAULT_SESSION)

    def open(self) -> None:
        """Take the project lease, restore the latest conversation, start bridges.

        Runs in the app's lifespan; ``shutdown`` undoes it, also after a failure.
        """
        self.bridge_tasks = []
        self.workspaces.remember(Path(self.config.cwd))
        if self.config.tutorial:
            if self.config.unrestricted:
                raise ValueError("Start the tutorial without --unrestricted")
            target = self.workspaces.target({"tutorial": "email"})
            self.store = ConversationStore(self.store.path, str(target))
            self.leases.enter_context(self.store.lease())
            self.workspaces.prepare_email()
            self.config = self.config.model_copy(
                update={
                    "cwd": str(target),
                    "prompt": None,
                    "show_libraries": False,
                    "bridge": [],
                }
            )
            self.libraries = WorkspaceLibraries(
                target,
                self.store.path.parent
                / "workspaces"
                / hashlib.sha256(self.config.cwd.encode()).hexdigest(),
                ["email"],
            )
            if self.activate_workspace:
                self.config = self.config.model_copy(
                    update={
                        "runner_env": {
                            **self.config.runner_env,
                            **self.activate_project(target, False),
                        }
                    }
                )
        else:
            self.leases.enter_context(self.store.lease())
        existing = self.store.list()
        saved = (
            self.store.load(existing[0]["id"])
            if existing and not self.config.prompt
            else None
        )
        self.reset_status()
        self.install(Conversation(self.selected_config(saved), self.store, saved))
        self.bridge_tasks = self.start_bridges()

    async def shutdown(self) -> None:
        for task in self.bridge_tasks:
            task.cancel()
        await asyncio.gather(*self.bridge_tasks, return_exceptions=True)
        for session in self.sessions.values():
            session.events.clear()
        await asyncio.gather(
            *(session.conversation.close() for session in self.sessions.values())
        )
        if self.libraries and not self.libraries.busy:
            self.libraries.discard()
        self.leases.close()


def install_chat(
    app: FastAPI,
    config: ChatConfig,
    is_approver: Callable[[str | None, Any], bool],
    activate_libraries: Callable[[list[Path], bool], None] | None = None,
    activate_workspace: Callable[[Path, bool], dict[str, str]] | None = None,
    *,
    allowed_hosts: Sequence[str] | None = None,
    remote: RemoteControl | None = None,
    list_approval_requests: Callable[[], list[dict[str, Any]]] | None = None,
    decide_approval_request: DecideRequest | None = None,
) -> None:
    from clauz3.approvals.login_links import APPROVER_SESSION_COOKIE

    sessions = SessionManager(
        app,
        config,
        activate_libraries,
        activate_workspace,
        list_approval_requests=list_approval_requests,
        decide_approval_request=decide_approval_request,
    )

    allowed_hostnames = (
        set(allowed_hosts) if allowed_hosts is not None else {"127.0.0.1"}
    )
    allow_remote_client = bool(
        allowed_hosts is not None and set(allowed_hosts) - {"127.0.0.1"}
    )

    def authorized(connection: Request | WebSocket, *, mutation: bool = False) -> bool:
        host = connection.headers.get("host", "")
        origin = connection.headers.get("origin")
        hostname = urlsplit("http://" + host).hostname
        forwarded_proto = (
            connection.headers.get("x-forwarded-proto", "")
            .partition(",")[0]
            .strip()
            .lower()
        )
        is_https = (
            connection.url.scheme in {"https", "wss"} or forwarded_proto == "https"
        )
        expected_origin = f"{'https' if is_https else 'http'}://{host}"
        # Remote control's gate pins a LAN request's Host to its address.
        lan = connection.scope.get(REMOTE_SCOPE) if remote is not None else None
        return bool(
            is_approver(
                connection.cookies.get(APPROVER_SESSION_COOKIE), connection.scope
            )
            and (hostname in allowed_hostnames or (lan and hostname == lan))
            and connection.client
            and (connection.client.host == "127.0.0.1" or allow_remote_client or lan)
            and connection.headers.get("sec-fetch-site") != "cross-site"
            and (not mutation or origin)
            and (not origin or origin == expected_origin)
        )

    @app.get("/api/workspaces")
    def workspace_list(request: Request) -> Response:
        if not authorized(request):
            raise HTTPException(401)
        return JSONResponse(
            {
                **sessions.workspaces.snapshot(sessions.config.cwd),
                "enabled": sessions.libraries is not None
                and sessions.activate_workspace is not None,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/workspace/libraries")
    def libraries(request: Request) -> Response:
        if not authorized(request):
            raise HTTPException(401)
        if sessions.libraries is None:
            raise HTTPException(
                404, "Library management is unavailable for this service"
            )
        try:
            return JSONResponse(
                {
                    **sessions.libraries.snapshot(),
                    "active": []
                    if sessions.conversation.closed
                    else sessions.conversation.config.libraries,
                },
                headers={"Cache-Control": "no-store"},
            )
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/workspace/libraries/{action}")
    async def library_action(
        action: str, request: Request, payload: dict[str, Any]
    ) -> Response:
        if not authorized(request, mutation=True):
            raise HTTPException(401)
        if sessions.libraries is None:
            raise HTTPException(
                404, "Library management is unavailable for this service"
            )
        if sessions.libraries.busy or sessions.switching:
            raise HTTPException(
                409, "A workspace or library operation is already in progress"
            )
        sessions.libraries.busy = True
        try:
            if action == "inspect":
                result = await asyncio.to_thread(
                    sessions.libraries.inspect, str(payload.get("source", ""))
                )
            elif action == "prepare":
                result = await asyncio.to_thread(
                    sessions.libraries.prepare,
                    str(payload.get("action", "")),
                    str(payload.get("source", "")),
                    str(payload.get("domain", "")),
                )
            elif action == "apply":
                # Library changes re-baseline the protected paths; never over
                # a protected change nobody accounted for.
                await asyncio.to_thread(sessions.check_baseline)
                if sessions.conversation.active():
                    raise ValueError(
                        "Wait for the current action to finish or press Stop "
                        "before applying library changes."
                    )
                sessions.check_alone("applying library changes")
                active = (
                    []
                    if sessions.conversation.closed
                    else sessions.conversation.config.libraries
                )
                result = await asyncio.to_thread(
                    sessions.libraries.apply, str(payload.get("id", "")), active
                )
                # The operator's change is the new protected baseline.
                await asyncio.to_thread(sessions.rebaseline)
            elif action == "select":
                domains = payload.get("domains")
                if not isinstance(domains, list) or not all(
                    isinstance(d, str) for d in domains
                ):
                    raise ValueError("Choose library names from the installed list")
                result = {"selected": sessions.libraries.select(domains)}
            elif action == "discard":
                sessions.libraries.discard()
                result = {"ok": True}
            elif action == "connect":
                token = payload.get("token")
                result = await asyncio.to_thread(
                    sessions.libraries.connect,
                    str(payload.get("service", "")),
                    str(payload.get("scope", "")),
                    token if isinstance(token, str) else None,
                )
            elif action == "disconnect":
                result = await asyncio.to_thread(
                    sessions.libraries.disconnect, str(payload.get("service", ""))
                )
            elif action == "setting":
                # Clearing must be explicit: a missing value is an error,
                # never a deletion of a secret that cannot be recovered.
                value = None if payload.get("unset") is True else payload.get("value")
                if payload.get("unset") is not True and not isinstance(value, str):
                    raise ValueError("Enter a value to save")
                domain = str(payload.get("domain", ""))
                result = {
                    "domain": domain,
                    "settings": await asyncio.to_thread(
                        sessions.libraries.set_setting,
                        domain,
                        str(payload.get("name", "")),
                        value,
                    ),
                }
            else:
                raise HTTPException(404)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (
            CredentialError,
            InstallError,
            OAuthError,
            SourceError,
            OSError,
            ValueError,
        ) as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            sessions.libraries.busy = False

    @app.get("/api/chat/conversations")
    def conversations(request: Request) -> Response:
        if not authorized(request):
            raise HTTPException(401)
        return JSONResponse(
            {"conversations": sessions.store.list()},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/chat/transcript")
    async def transcript(request: Request) -> Response:
        if not authorized(request):
            raise HTTPException(401)
        return Response(
            json.dumps(
                {
                    "history": sessions.conversation.history,
                    **sessions.conversation.state(),
                }
            ),
            media_type="application/json",
            headers={
                "Content-Disposition": (
                    'attachment; filename="clauz3-conversation.json"'
                ),
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/chat/handoff")
    async def handoff(request: Request, payload: dict[str, Any]) -> Response:
        if not authorized(request, mutation=True):
            raise HTTPException(401)
        identifier = payload.get("conversationId")
        if not isinstance(identifier, str) or not identifier:
            raise HTTPException(400, "Choose a conversation to copy")
        # Pin the requested ID: switching chats during a click must not export
        # a different conversation. No awaits until the snapshot is complete.
        try:
            if identifier == sessions.conversation.identifier:
                sessions.conversation.persist()
            result = sessions.store.handoff(identifier)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                500, "Could not save the conversation snapshot"
            ) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/workspace/files")
    def files(request: Request, path: str = "", hidden: bool = False) -> Response:
        if not authorized(request):
            raise HTTPException(401)
        return JSONResponse(
            browse(Path(sessions.config.cwd), path, hidden=hidden),
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[Any]:
        async with previous_lifespan(app) as state:
            try:
                sessions.open()
                yield state
            finally:
                await sessions.shutdown()

    app.router.lifespan_context = lifespan

    @app.websocket("/api/chat/acp")
    async def socket(websocket: WebSocket) -> None:
        if not authorized(websocket, mutation=True):
            # Accept only to deliver the close code; never send workspace data.
            await websocket.accept()
            await websocket.close(code=1008)
            return
        previous = sessions.attached_tab
        if previous is None and (sessions.switching or sessions.replacing):
            # Mid-replace (a chat bridge's New, say): attaching now would subscribe
            # the tab to the conversation being closed.
            await websocket.accept()
            await websocket.close(code=1013, reason="Workspace is switching")
            return
        if previous is not None:
            # A switch in flight rebinds the attached tab, so a takeover waits.
            if (
                websocket.query_params.get("takeover") != "1"
                or sessions.switching
                or sessions.replacing
            ):
                await websocket.accept()
                await websocket.close(code=1013, reason="Workspace open in another tab")
                return
            # The displaced tab offers its own "Use here" rather than reconnecting.
            if (
                previous.client_state is WebSocketState.CONNECTED
                and previous.application_state is WebSocketState.CONNECTED
            ):
                # A concurrent takeover or dead transport may already have closed
                # the peer socket; that tab is displaced either way.
                with suppress(RuntimeError, WebSocketDisconnect):
                    await previous.close(code=4001, reason="Opened in another tab")
        await websocket.accept()
        sessions.attached_tab = websocket
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        sessions.conversation.subscriber = queue
        await websocket.send_json(
            {
                "method": "clauz3/restore",
                "params": {
                    "history": sessions.conversation.history,
                    **sessions.conversation.state(),
                },
            }
        )

        def start() -> asyncio.Task[None]:
            task = asyncio.create_task(sessions.conversation.start())
            task.add_done_callback(
                lambda task: None if task.cancelled() else task.exception()
            )
            return task

        startup = start()

        def idle() -> None:
            if sessions.libraries and sessions.libraries.busy:
                raise ValueError("Wait for the library operation to finish")
            if not startup.done():
                raise ValueError("Wait for agent startup to finish")
            if sessions.conversation.active():
                raise ValueError(
                    "Wait for the action to finish or press Stop "
                    "before switching conversations"
                )

        def installed_with_dependencies(domains: object) -> list[str]:
            assert sessions.libraries is not None
            if not isinstance(domains, list) or not all(
                isinstance(d, str) for d in domains
            ):
                raise ValueError("Choose library names from the installed list")
            # Libraries removed since the conversation last ran are dropped.
            return sessions.libraries.usable(domains)

        async def replace(
            identifier: str | None,
            configure: Callable[[dict[str, Any] | None], ChatConfig],
        ) -> None:
            nonlocal startup
            sessions.replacing = True
            try:
                await sessions.conversation.close()
                # Load after closing so the record includes the final saved state.
                saved = sessions.store.load(identifier) if identifier else None
                sessions.reset_status()
                while not queue.empty():
                    queue.get_nowait()
                sessions.install(
                    Conversation(
                        configure(saved).model_copy(update={"prompt": None}),
                        sessions.store,
                        saved,
                    )
                )
                if sessions.attached_tab is websocket:
                    sessions.conversation.subscriber = queue
                await websocket.send_json(
                    {
                        "method": "clauz3/restore",
                        "params": {
                            "history": sessions.conversation.history,
                            **sessions.conversation.state(),
                        },
                    }
                )
                startup = start()
            finally:
                sessions.replacing = False

        async def send() -> None:
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    sessions.conversation.persist()
                    message = {
                        "method": "clauz3/state",
                        "params": sessions.conversation.state(),
                    }
                await websocket.send_json(message)

        sender = asyncio.create_task(send())
        try:
            while True:
                raw = await websocket.receive_text()
                if not authorized(websocket, mutation=True):
                    # A phone whose remote session Stop revoked gets nothing
                    # more done on a socket that outlived it.
                    await websocket.close(code=1008)
                    break
                if len(raw.encode()) > 100_000:
                    raise ValueError("Message too large")
                try:
                    message = json.loads(raw)
                    method = message.get("method")
                    if method == "session/prompt":
                        if sessions.libraries and sessions.libraries.busy:
                            raise ValueError("Wait for the library operation to finish")
                        prompt = message.get("params", {}).get("prompt")
                        if not isinstance(prompt, str):
                            raise ValueError("Expected a text prompt")
                        await websocket.send_json(
                            {
                                "method": "clauz3/queued",
                                "params": sessions.conversation.submit(prompt),
                            }
                        )
                    elif method == "session/cancel":
                        # Stop ends the turn; the mailbox stays until cleared.
                        await sessions.conversation.close()
                    elif method == "clauz3/queue_clear":
                        sessions.conversation.clear_queue()
                    elif method == "clauz3/queue_resume":
                        sessions.conversation.resume_queue()
                    elif method in {"clauz3/queue_cancel", "clauz3/queue_edit"}:
                        params = message.get("params", {})
                        identifier = str(params.get("id", ""))
                        if method == "clauz3/queue_cancel":
                            sessions.conversation.cancel_queued(identifier)
                        else:
                            text = params.get("text")
                            if not isinstance(text, str):
                                raise ValueError("Expected a text prompt")
                            sessions.conversation.edit_queued(identifier, text)
                    elif method == "clauz3/workspace":
                        if (
                            sessions.libraries is None
                            or sessions.activate_workspace is None
                        ):
                            raise ValueError("Workspace switching is unavailable")
                        if sessions.libraries.busy or sessions.switching:
                            raise ValueError("Wait for the library operation to finish")
                        params = message.get("params", {})
                        destination = sessions.workspaces.target(params)
                        tutorial = sessions.workspaces.is_tutorial(destination)
                        reset = params.get("reset") is True
                        if reset and (
                            not tutorial or params.get("confirmReset") is not True
                        ):
                            raise ValueError("Confirm resetting the email tutorial")
                        if tutorial and sessions.config.unrestricted:
                            raise ValueError(
                                "Start the tutorial without --unrestricted"
                            )
                        if str(destination) == sessions.config.cwd and not reset:
                            await websocket.send_json(
                                {
                                    "method": "clauz3/workspace_changed",
                                    "params": sessions.workspaces.snapshot(
                                        sessions.config.cwd
                                    ),
                                }
                            )
                            continue
                        active = not startup.done() or sessions.conversation.active()
                        if active and params.get("stop") is not True:
                            await websocket.send_json(
                                {"method": "clauz3/confirm_workspace", "params": params}
                            )
                            continue
                        sessions.check_alone("switching workspace")
                        next_store = ConversationStore(
                            sessions.store.path, str(destination)
                        )
                        next_leases = ExitStack()
                        if str(destination) != sessions.config.cwd:
                            next_leases.enter_context(next_store.lease())
                        sessions.switching = True
                        try:
                            # Acquire the destination before stopping the source.
                            # An already-open destination leaves the source running.
                            if not startup.done():
                                startup.cancel()
                                await asyncio.gather(startup, return_exceptions=True)
                            await sessions.conversation.close()
                            await sessions.close_others()
                            sessions.libraries.discard()
                            if tutorial:
                                sessions.workspaces.prepare_email(reset=reset)
                            storage = (
                                sessions.store.path.parent
                                / "workspaces"
                                / hashlib.sha256(str(destination).encode()).hexdigest()
                            )
                            if reset:
                                next_store.clear()
                                (storage / "libraries.json").unlink(missing_ok=True)
                            next_manager = WorkspaceLibraries(
                                destination, storage, ["email"] if tutorial else []
                            )
                            if not tutorial and not next_manager.preferences.exists():
                                next_manager.select(next_manager.installed())
                            runner_env = {
                                **sessions.config.runner_env,
                                **sessions.activate_project(destination, reset),
                            }
                            # Custom skills and startup prompts belong to the
                            # launching workspace.
                            sessions.config = sessions.config.model_copy(
                                update={
                                    "cwd": str(destination),
                                    "runner_env": runner_env,
                                    "status_file": str(
                                        Path(sessions.config.status_file).with_name(
                                            f"runs-{uuid4().hex}.json"
                                        )
                                    ),
                                    "bridge": sessions.launch_bridge
                                    if str(destination) == sessions.launch_project
                                    else [],
                                    "libraries": next_manager.selected,
                                    "workspace_edit_available": sessions.launch_edit
                                    and str(destination) == sessions.launch_project,
                                    # The server's default tier belongs to the
                                    # launch project only.
                                    "workspace_edit": sessions.launch_workspace_edit
                                    if str(destination) == sessions.launch_project
                                    else None,
                                    "prompt": None,
                                    "startup_error": "",
                                    "show_libraries": False,
                                }
                            )
                            if str(destination) != sessions.store.project:
                                sessions.leases.close()
                                sessions.leases = next_leases.pop_all()
                            sessions.store, sessions.libraries = (
                                next_store,
                                next_manager,
                            )
                            sessions.workspaces.remember(destination)
                            existing = sessions.store.list()
                            saved = (
                                sessions.store.load(existing[0]["id"])
                                if existing
                                else None
                            )
                            sessions.reset_status()
                            while not queue.empty():
                                queue.get_nowait()
                            sessions.install(
                                Conversation(
                                    sessions.selected_config(saved),
                                    sessions.store,
                                    saved,
                                )
                            )
                            if sessions.attached_tab is websocket:
                                sessions.conversation.subscriber = queue
                            await websocket.send_json(
                                {
                                    "method": "clauz3/workspace_changed",
                                    "params": sessions.workspaces.snapshot(
                                        sessions.config.cwd
                                    ),
                                }
                            )
                            await websocket.send_json(
                                {
                                    "method": "clauz3/restore",
                                    "params": {
                                        "history": sessions.conversation.history,
                                        **sessions.conversation.state(),
                                    },
                                }
                            )
                            startup = start()
                        finally:
                            sessions.switching = False
                            next_leases.close()
                    elif method == "clauz3/rename":
                        params = message.get("params", {})
                        sessions.store.rename(
                            str(params.get("id", "")), str(params.get("title", ""))
                        )
                        await websocket.send_json(
                            {
                                "method": "clauz3/conversations",
                                "params": {"conversations": sessions.store.list()},
                            }
                        )
                    elif method in {"clauz3/new", "clauz3/select"}:
                        idle()
                        params = message.get("params", {})
                        if method == "clauz3/select":
                            identifier = str(params.get("id", ""))
                            if (
                                identifier == sessions.conversation.identifier
                                and not sessions.conversation.closed
                            ):
                                continue
                            sessions.check_unclaimed(identifier)
                            selected = sessions.store.load(identifier)
                            # Its recorded files too: a saved chat whose files
                            # changed would de-authorize the current ones.
                            sessions.check_libraries(
                                selected["state"].get(
                                    "libraries", sessions.config.libraries
                                ),
                                selected["state"].get("libraryFingerprint"),
                            )
                            adapter = await sessions.adapter_check(
                                selected["state"].get("agent", "claude")
                            )
                            await replace(
                                identifier,
                                partial(sessions.selected_config, adapter=adapter),
                            )
                            continue
                        requested_agent = params.get("agent", sessions.config.agent)
                        providers.provider(requested_agent)
                        requested_edit = params.get("workspaceEdit")
                        if requested_edit is not None and not isinstance(
                            requested_edit, bool
                        ):
                            raise ValueError("workspaceEdit must be true or false")
                        if (
                            sessions.config.workspace_edit is not None
                            if requested_edit is None
                            else requested_edit
                        ):
                            # Before this chat is stopped.
                            providers.check_workspace_edit(
                                requested_agent,
                                sessions.config.unrestricted,
                                server=sessions.edit_available(),
                            )
                        providers.check_mode(
                            requested_agent,
                            sessions.config.unrestricted,
                            browser_ui=True,
                        )
                        domains = (
                            None
                            if sessions.libraries is None
                            or params.get("domains") is None
                            else installed_with_dependencies(params["domains"])
                        )
                        # What this New would start with, stale defaults dropped.
                        target = (
                            None
                            if sessions.libraries is None
                            else sessions.libraries.usable(sessions.libraries.selected)
                            if domains is None
                            else domains
                        )
                        wanted_edit = (
                            sessions.config.workspace_edit is not None
                            if requested_edit is None
                            else requested_edit
                        )
                        if (
                            requested_agent == sessions.conversation.config.agent
                            and wanted_edit
                            == (sessions.conversation.config.workspace_edit is not None)
                            and not sessions.conversation.turn
                            and not sessions.conversation.ended
                            # A chat that cannot start (e.g. a mode refusal)
                            # is never reused, so New always recovers.
                            and not sessions.conversation.config.startup_error
                            and not sessions.conversation.history_limited
                            and (
                                sessions.libraries is None
                                or target is not None
                                and target == sessions.conversation.config.libraries
                                and sessions.libraries.fingerprint(target)
                                == sessions.conversation.config.library_fingerprint
                            )
                        ):
                            # Repeated New clicks should not fill the sidebar
                            # with unused chats. A changed selection still starts
                            # a new agent with freshly constructed authority.
                            continue
                        if target is not None:
                            sessions.check_libraries(target, None)
                        if requested_agent != sessions.config.agent:
                            # Refuse an unavailable runtime before stopping this chat.
                            candidate = providers.command(requested_agent)
                            providers.check_runtime(
                                requested_agent, candidate, sessions.config.unrestricted
                            )
                        adapter = await sessions.adapter_check(requested_agent)
                        if adapter:
                            raise ValueError(adapter)
                        await replace(
                            None,
                            partial(
                                sessions.selected_config,
                                domains=domains,
                                agent=requested_agent,
                                adapter=adapter,
                                workspace_edit=wanted_edit,
                            ),
                        )
                    elif method == "clauz3/libraries":
                        idle()
                        if sessions.libraries is None:
                            raise ValueError("Library management is unavailable")
                        params = message.get("params", {})
                        domains = installed_with_dependencies(params.get("domains"))
                        current = sessions.conversation.config.libraries
                        files_unchanged = (
                            not sessions.conversation.config.libraries_changed
                            and sessions.unchanged(
                                current,
                                sessions.conversation.config.library_fingerprint,
                            )
                        )
                        added = sorted(set(domains) - set(current))
                        removed = sorted(set(current) - set(domains))
                        if not added and not removed and files_unchanged:
                            continue
                        sessions.check_libraries(
                            domains, sessions.libraries.fingerprint(domains)
                        )
                        started = sessions.conversation.turn > 0
                        widening = bool(added) or not files_unchanged
                        if started and widening and params.get("confirm") is not True:
                            await websocket.send_json(
                                {
                                    "method": "clauz3/confirm_libraries",
                                    "params": {
                                        "domains": domains,
                                        "added": added,
                                        "removed": removed,
                                        "updated": not files_unchanged,
                                    },
                                }
                            )
                            continue
                        adapter = await sessions.adapter_check(
                            sessions.conversation.config.agent
                        )
                        await replace(
                            sessions.conversation.identifier,
                            partial(
                                sessions.selected_config,
                                domains=domains,
                                accept_changes=True,
                                pause=started and widening,
                                adapter=adapter,
                            ),
                        )
                        if started:
                            changes = [
                                *(f"added {d}" for d in added),
                                *(f"removed {d}" for d in removed),
                                *(
                                    ["updated library files"]
                                    if not files_unchanged
                                    else []
                                ),
                            ]
                            sessions.conversation.library_changes += changes
                            sessions.conversation.publish(
                                {
                                    "method": "clauz3/libraries_changed",
                                    "params": {
                                        "added": added,
                                        "removed": removed,
                                        "updated": not files_unchanged,
                                        "paused": (
                                            sessions.conversation.config.approvals_paused
                                        ),
                                        "turn": sessions.conversation.turn,
                                    },
                                }
                            )
                    else:
                        raise ValueError("Unsupported workspace operation")
                except (OSError, ValueError, AttributeError, TypeError) as exc:
                    await websocket.send_json(
                        {"method": "clauz3/notice", "params": {"text": str(exc)}}
                    )
        except (WebSocketDisconnect, ValueError):
            pass
        except RuntimeError:
            # Another tab took over and closed this socket.
            if sessions.attached_tab is websocket:
                raise
        finally:
            if sessions.attached_tab is websocket:
                sessions.attached_tab = None
                sessions.conversation.subscriber = None
            sender.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await sender
