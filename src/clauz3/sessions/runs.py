"""Supervise owned workers and retain bounded, read-only run status."""

import asyncio
import json
import math
import os
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import weakref
import webbrowser
from collections.abc import Awaitable, Callable
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen
from uuid import uuid4

from clauz3.approvals.client import (
    APPROVAL_EXPIRED_EXIT,
    ApprovalExpiredError,
    ApprovalServiceError,
    configured_service_url,
)
from clauz3.auth.consent import CALLBACK_FD_ENV, CONSENT_URL, callback_socket
from clauz3.auth.host import Handoff, linger
from clauz3.diagnostics.proof import (
    CONSENT_PENDING,
    DEADLINE_EXCEEDED,
    HEARTBEAT,
    NOT_CONNECTED,
)
from clauz3.libraries.layout import expand_import_roots
from clauz3.sessions.protected import (
    SNAPSHOT_ENV,
    ProtectedPathsChanged,
    Snapshot,
    environment_problem,
    protected_findings,
)

#: The proof's CPU-time budget, in seconds of the worker's CPU time.
PROOF_TIMEOUT_ENV = "CLAUZ3_PROOF_TIMEOUT_SECONDS"
DEFAULT_PROOF_TIMEOUT = 30.0
#: The wall-clock backstop, in seconds; defaults to a multiple of the budget.
PROOF_WALL_TIMEOUT_ENV = "CLAUZ3_PROOF_WALL_TIMEOUT_SECONDS"
WALL_TIMEOUT_FACTOR = 10.0
STATUS_FILE_ENV = "CLAUZ3_RUN_STATUS_FILE"
# The per-session bearer token of a bridge served over loopback HTTP
# (clauz3 start --bridge-outside-agent). The bridge removes it from its own
# environment on startup, so its workers and approved programs never see it.
BRIDGE_TOKEN_ENV = "CLAUZ3_BRIDGE_TOKEN"
_TERMINAL = {"completed", "refused", "failed", "cancelled", "approval_expired"}
_WORKER_PHASES = {
    "checking",
    "proving",
    "submitting_approval",
    "executing",
    DEADLINE_EXCEEDED,
    HEARTBEAT,
    NOT_CONNECTED,
    CONSENT_PENDING,
    CONSENT_URL,
}


def _positive_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return value


def proof_timeout() -> float:
    """The operator's proof budget in CPU seconds."""
    return _positive_seconds(PROOF_TIMEOUT_ENV, DEFAULT_PROOF_TIMEOUT)


def proof_wall_timeout() -> float:
    """The wall-clock backstop: how long a proof may take however busy the host.

    It bounds how long a starved or stuck worker can hold the agent's call, and
    is never shorter than the CPU budget, which it would otherwise shadow.
    """
    cpu = proof_timeout()
    wall = _positive_seconds(PROOF_WALL_TIMEOUT_ENV, WALL_TIMEOUT_FACTOR * cpu)
    if wall < cpu:
        raise ValueError(
            f"{PROOF_WALL_TIMEOUT_ENV} ({wall:g}) must be at least "
            f"{PROOF_TIMEOUT_ENV} ({cpu:g})"
        )
    return wall


def deadline_message(
    kind: str,
    *,
    cpu_budget: float,
    cpu_used: float,
    wall_used: float,
    load: float | None = None,
    cores: int | None = None,
) -> str:
    """Tell the agent a proof hit its deadline, which is not a disproof.

    >>> cpu = deadline_message("cpu", cpu_budget=30, cpu_used=30.1,
    ...                        wall_used=41.6)
    >>> print(cpu.split(". ")[0])  # doctest: +NORMALIZE_WHITESPACE
    Proof deadline: the proof used its whole 30s CPU budget
    (42s of wall time) without finishing
    >>> "This is a deadline, not a disproof" in cpu, PROOF_TIMEOUT_ENV in cpu
    (True, True)
    >>> wall = deadline_message("wall", cpu_budget=30, cpu_used=4.2,
    ...                         wall_used=300, load=612, cores=10)
    >>> print(wall.split(". ")[0])  # doctest: +NORMALIZE_WHITESPACE
    Proof deadline: the proof got only 4.2s of CPU time in 300s of wall time
    (its CPU budget is 30s), so the machine is likely overloaded
    (load average 612 on 10 cores)
    >>> "nothing ran" in wall, PROOF_WALL_TIMEOUT_ENV in wall
    (True, True)
    """
    outcome = (
        "This is a deadline, not a disproof: nothing was shown false, "
        "approval was not requested and nothing ran."
    )
    if kind == "cpu":
        return (
            f"Proof deadline: the proof used its whole {cpu_budget:g}s CPU budget "
            f"({wall_used:.0f}s of wall time) without finishing. {outcome} "
            "To continue, simplify or split the program, or ask the operator to "
            f"raise {PROOF_TIMEOUT_ENV} for this server."
        )
    machine = (
        f" (load average {load:.0f} on {cores} cores)"
        if load is not None and cores
        else ""
    )
    return (
        f"Proof deadline: the proof got only {cpu_used:.1f}s of CPU time in "
        f"{wall_used:.0f}s of wall time (its CPU budget is {cpu_budget:g}s), so "
        f"the machine is likely overloaded{machine}. {outcome} Retry when the "
        "machine is less busy; the operator can reduce the load or raise "
        f"{PROOF_WALL_TIMEOUT_ENV} for this server."
    )


def _load_average() -> float | None:
    """The one-minute load average, or None where the host cannot report it."""
    try:
        return os.getloadavg()[0]
    except OSError:  # Documented: some containers expose no load average.
        return None


def check_protected_session(protected: Snapshot, roots: list[Path]) -> None:
    """Refuse a workspace-edit bridge the snapshot cannot back.

    This interpreter must live outside the project, and every trusted root
    inside the project must be covered by the snapshot (one outside
    ``cz3tools/``, say ``src/layers/x/trusted``, would be editable).
    """
    if problem := environment_problem(protected.project):
        raise ValueError(f"workspace edit: {problem}")
    project = protected.project.resolve()
    for root in roots:
        # The path imports use, and the real one; either must be covered.
        paths = [Path(os.path.normpath(root)), root.resolve()]
        keys = [
            p.relative_to(project).as_posix()
            for p in paths
            if p.is_relative_to(project)
        ]
        if keys and not any(key in protected.entries for key in keys):
            raise ValueError(
                f"workspace edit: the trusted root {keys[0]} is not a protected "
                "path, so the agent could edit it. Install the library under "
                ".clauz3/ (clauz3 install) or cz3tools/."
            )


class Runs:
    def __init__(
        self,
        cwd: Path,
        roots: list[Path],
        *,
        status_file: Path | None = None,
        protected: Snapshot | None = None,
        protected_file: Path | None = None,
    ) -> None:
        self.cwd = cwd
        self.roots = roots
        # A workspace-edit session's startup snapshot of its protected paths.
        self.protected = protected
        # The worker's import guard reads it from a private file: the bridge's
        # own snapshot file, or a copy.
        self.protected_file: str | None = None
        # Bytecode goes to, and is read only from, a private folder: a .pyc
        # planted in a project __pycache__ is never loaded.
        self.pycache: str | None = None
        if protected is not None:
            check_protected_session(protected, roots)
            if protected_file is not None:
                self.protected_file = str(protected_file)
            else:
                descriptor, self.protected_file = tempfile.mkstemp(
                    prefix="clauz3-protected-", suffix=".json"
                )
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(protected.to_json())
                weakref.finalize(self, os.unlink, self.protected_file)
            self.pycache = tempfile.mkdtemp(prefix="clauz3-pycache-")
            weakref.finalize(self, shutil.rmtree, self.pycache, True)
        self.timeout = proof_timeout()
        self.wall_timeout = proof_wall_timeout()
        self.records: dict[str, dict[str, object]] = {}
        self.started: dict[str, float] = {}
        self.status_file = status_file

    def status(self) -> list[dict[str, object]]:
        result = []
        for run_id, record in self.records.items():
            copy = dict(record)
            if record["phase"] not in _TERMINAL:
                copy["elapsed_seconds"] = round(
                    time.monotonic() - self.started[run_id], 3
                )
            result.append(copy)
        return result

    def _write_status(self) -> None:
        if self.status_file is not None:
            # The launcher owns this path in a private temporary directory.
            # Atomic replacement lets the UI observe real worker progress
            # independently of ACP's optional MCP progress forwarding.
            # Display failures must not interrupt approved execution.
            with suppress(OSError):
                temporary = self.status_file.with_suffix(".tmp")
                temporary.write_text(json.dumps(self.status()))
                temporary.replace(self.status_file)

    async def run(
        self, source: str, notify: Callable[[dict[str, object]], Awaitable[None]]
    ) -> str:
        # Bound worker count, including accidental concurrent retries.
        if any(r["phase"] not in _TERMINAL for r in self.records.values()):
            return (
                "exit code: 2\nA run is still active. "
                "Use status to inspect it before retrying."
            )
        while len(self.records) >= 20:
            oldest = next(iter(self.records))
            del self.records[oldest], self.started[oldest]
        run_id = str(uuid4())
        started = time.monotonic()
        # The worker enforces the CPU budget itself; this is the backstop.
        deadline = started + self.wall_timeout
        record: dict[str, object] = {
            "run_id": run_id,
            "phase": "checking",
            "proof_timeout_seconds": self.timeout,
            "proof_wall_timeout_seconds": self.wall_timeout,
            "elapsed_seconds": 0.0,
            "source_sha256": sha256(source.encode()).hexdigest(),
        }
        self.records[run_id] = record
        self.started[run_id] = started
        finished_proving = asyncio.Event()
        approval_requested_at = 0.0
        timed_out = False
        cpu_expired = False
        protected_changes: list[str] = []
        execution_started = False
        process: asyncio.subprocess.Process | None = None
        tasks: list[asyncio.Task[None]] = []
        transport: asyncio.ReadTransport | None = None
        read_fd, write_fd = os.pipe()
        gate_read, gate_write = os.pipe()
        lifetime_read, lifetime_write = os.pipe()
        # The run's consent callbacks: the worker serves this socket, and if a
        # flow is unfinished when the program returns, this bridge keeps
        # serving it so late consent is stored without holding up the run.
        callback = callback_socket()
        handoffs: list[dict[str, Any]] = []
        notifications: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=1)

        def update(event: dict[str, object]) -> None:
            if event.get("phase") == "proving" and "description" in event:
                for key in (
                    "line",
                    "column",
                    "call",
                    "effect",
                    "predicate",
                    "conclusion",
                    "result",
                    "source_kind",
                    "module",
                ):
                    record.pop(key, None)
            record.update(event)
            record["elapsed_seconds"] = round(time.monotonic() - started, 3)
            self._write_status()
            # A slow/disconnected MCP consumer must not block supervision.
            if notifications.full():
                notifications.get_nowait()
            notifications.put_nowait(dict(record))

        async def send_notifications() -> None:
            while True:
                event = await notifications.get()
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await notify(event)

        async def read_progress(reader: asyncio.StreamReader) -> None:
            nonlocal execution_started, cpu_expired, approval_requested_at
            while line := await reader.readline():
                if not line.endswith(b"\n"):
                    if timed_out or cpu_expired:
                        return  # SIGKILL may interrupt the worker's final write.
                    raise ValueError("truncated worker progress message")
                event = json.loads(line)
                # Checked here, never kept in the status record.
                modules = event.pop("project_modules", [])
                phase = event.get("phase")
                if phase not in _WORKER_PHASES:
                    raise ValueError("invalid worker progress phase")
                if phase == CONSENT_URL:
                    if not execution_started:
                        raise ValueError("consent_url reported before execution")
                    # The link admits a callback, so it is opened here and
                    # never copied into the record the agent reads.
                    open_consent(_consent_url(event))
                    # Non-secret: what was asked, so the run card can say
                    # consent is waiting in the browser. Never the link.
                    grant = event.get("grant")
                    if isinstance(grant, str):
                        update({"consent": grant})
                    continue
                if phase == CONSENT_PENDING:
                    if not execution_started:
                        raise ValueError("consent_pending reported before execution")
                    # Kept out of the record: the handoff holds the PKCE
                    # verifier, and the record reaches the agent.
                    handoffs.append(_handoff(event))
                    continue
                if phase == NOT_CONNECTED:
                    if not execution_started:
                        raise ValueError("not_connected reported before execution")
                    update({"not_connected": _not_connected(event)})
                    continue
                if phase in {HEARTBEAT, DEADLINE_EXCEEDED}:
                    if finished_proving.is_set():
                        raise ValueError("proof deadline reported after the proof")
                    cpu_expired = cpu_expired or phase == DEADLINE_EXCEEDED
                    # Not lifecycle phases: keep the last real one.
                    update({k: v for k, v in event.items() if k != "phase"})
                    continue
                if phase in {"submitting_approval", "executing"} and (
                    self.protected is not None and process is not None
                ):
                    # Before approval (the agent may have edited while the
                    # proof ran) and again before execution (and while the
                    # approver decided). The worker waits at the gate.
                    found = await asyncio.to_thread(
                        protected_findings, self.protected, modules
                    )
                    if found:
                        protected_changes.extend(found)
                        _kill(process)
                        return
                if phase == "submitting_approval":
                    if timed_out or cpu_expired or time.monotonic() >= deadline:
                        continue
                    # This synchronous transition wins or loses against the
                    # watchdog as one event-loop operation. The worker cannot
                    # POST until it receives this acknowledgement.
                    finished_proving.set()
                    approval_requested_at = time.monotonic()
                    os.write(gate_write, b"1")
                elif phase == "executing":
                    if not finished_proving.is_set():
                        raise ValueError("execution reported before proof completion")
                    execution_started = True
                    # A worker that already exited has nothing to release.
                    with suppress(BrokenPipeError):
                        os.write(gate_write, b"1")
                update(event)

        def refuse(found: list[str]) -> str:
            message = str(ProtectedPathsChanged(found))
            update(
                {
                    "phase": "refused",
                    "protected_paths_changed": found,
                    "reason": message,
                    "exit_code": 2,
                }
            )
            return f"run id: {run_id}\nphase: refused\nexit code: 2\n{message}"

        def service_record(request_id: str) -> dict[str, object] | None:
            """The approval service's record of ``request_id``, if it answers."""
            try:
                service = configured_service_url(cwd=self.cwd)
                if service is None:
                    return None
                with urlopen(
                    f"{service}/requests/{quote(request_id, safe='')}", timeout=1
                ) as response:
                    raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    return None
                payload = json.loads(raw)
            except (ApprovalServiceError, URLError, OSError, ValueError):
                return None
            if isinstance(payload, dict) and payload.get("request_id") == request_id:
                return payload
            return None

        def pending(request_id: str) -> bool:
            payload = service_record(request_id)
            return payload is not None and payload.get("status") == "pending"

        def shown(request_id: str) -> bool | None:
            """Whether an approval page displayed the request; None if unknown."""
            payload = service_record(request_id) if request_id else None
            if payload is None or "expired_at" not in payload:
                return None  # No answer, or a service that does not record it.
            return payload.get("first_shown_at") is not None

        async def poll_approval() -> None:
            while True:
                if record.get("phase") == "submitting_approval":
                    request_id = str(record.get("request_id", ""))
                    is_pending = bool(request_id) and await asyncio.to_thread(
                        pending, request_id
                    )
                    if is_pending and record.get("phase") == "submitting_approval":
                        update({"phase": "awaiting_approval"})
                await asyncio.sleep(0.25)

        async def deadline_watch() -> None:
            nonlocal timed_out
            try:
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    await finished_proving.wait()
            except TimeoutError:
                if not finished_proving.is_set():
                    timed_out = True
                    if process is not None:
                        _kill(process)

        try:
            if self.protected is not None:
                found = await asyncio.to_thread(protected_findings, self.protected, [])
                if found:
                    return refuse(found)
            reader = asyncio.StreamReader()
            protocol = asyncio.StreamReaderProtocol(reader)
            transport, _ = await asyncio.get_running_loop().connect_read_pipe(
                lambda: protocol, os.fdopen(read_fd, "rb")
            )
            read_fd = -1
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-P",
                # Proofs must not write bytecode into protected folders.
                *(["-B"] if self.protected is not None else []),
                "-m",
                "clauz3.sessions.worker",
                str(write_fd),
                # The worker's own CPU budget, in seconds of its CPU time.
                str(self.timeout),
                str(gate_read),
                str(lifetime_read),
                "run",
                "-",
                # The same ordered roots the approval service authorized.
                *[
                    arg
                    for root in expand_import_roots([self.cwd])
                    for arg in ("--import-root", str(root))
                ],
                *[arg for root in self.roots for arg in ("--trusted-root", str(root))],
                cwd=self.cwd,
                env={
                    **os.environ,
                    CALLBACK_FD_ENV: str(callback.fileno()),
                    **(
                        {
                            SNAPSHOT_ENV: self.protected_file,
                            "PYTHONPYCACHEPREFIX": self.pycache,
                        }
                        if self.protected_file is not None and self.pycache
                        else {}
                    ),
                },
                pass_fds=(write_fd, gate_read, lifetime_read, callback.fileno()),
                start_new_session=True,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            os.close(write_fd)
            os.close(gate_read)
            os.close(lifetime_read)
            write_fd = gate_read = lifetime_read = -1
            update({"phase": "checking"})
            reader_task = asyncio.create_task(read_progress(reader))
            tasks = [
                reader_task,
                asyncio.create_task(poll_approval()),
                asyncio.create_task(deadline_watch()),
                asyncio.create_task(send_notifications()),
            ]
            output_task = asyncio.create_task(process.communicate(source.encode()))
            try:
                # Observe a broken progress channel immediately, even during
                # approval waits. EOF itself is normal when the worker exits.
                await asyncio.wait(
                    (output_task, reader_task), return_when=asyncio.FIRST_COMPLETED
                )
                if reader_task.done():
                    await reader_task
                output, _ = await output_task
                await reader_task
            finally:
                output_task.cancel()
                with suppress(asyncio.CancelledError):
                    await output_task
            if protected_changes:
                return refuse(protected_changes)
            if timed_out or cpu_expired:
                kind = "cpu" if cpu_expired else "wall"
                message = deadline_message(
                    kind,
                    cpu_budget=self.timeout,
                    cpu_used=float(cast(float, record.get("cpu_seconds", 0.0))),
                    wall_used=time.monotonic() - started,
                    load=_load_average(),
                    cores=os.cpu_count(),
                )
                update(
                    {
                        "phase": "refused",
                        "deadline": kind,
                        "reason": message,
                        "exit_code": 2,
                    }
                )
                return (
                    f"run id: {run_id}\nphase: refused\nexit code: 2\n{message}\n"
                    f"Last obligation: {json.dumps(record)}"
                )
            code = process.returncode
            if (
                code == APPROVAL_EXPIRED_EXIT
                and finished_proving.is_set()
                and not execution_started
            ):
                waited = time.monotonic() - approval_requested_at
                was_shown = await asyncio.to_thread(
                    shown, str(record.get("request_id", ""))
                )
                message = str(ApprovalExpiredError(waited, shown=was_shown))
                message = message[0].upper() + message[1:]
                update(
                    {
                        "phase": "approval_expired",
                        "approval_wait_seconds": round(waited, 3),
                        "approval_shown": was_shown,
                        "reason": message,
                        "exit_code": code,
                    }
                )
                return (
                    f"run id: {run_id}\nphase: approval_expired\nexit code: {code}\n"
                    f"{message}\n{output.decode(errors='replace')}\n"
                    f"Status: {json.dumps(record)}"
                )
            phase = (
                "completed"
                if code == 0
                else ("failed" if execution_started else "refused")
            )
            update({"phase": phase, "exit_code": code})
            return (
                f"run id: {run_id}\nphase: {phase}\nexit code: {code}\n"
                f"{output.decode(errors='replace')}\nStatus: {json.dumps(record)}"
            )
        except asyncio.CancelledError:
            update({"phase": "cancelled"})
            raise
        except Exception as exc:
            update({"phase": "failed", "reason": str(exc)})
            raise
        finally:
            if process is not None:
                _kill(process)
                await process.wait()
            for task in tasks:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            if transport is not None:
                transport.close()
            if handoffs:
                threading.Thread(
                    target=_linger,
                    args=(callback, handoffs, list(self.roots)),
                    daemon=True,
                ).start()
            else:
                callback.close()
            for fd in (
                read_fd,
                write_fd,
                gate_read,
                gate_write,
                lifetime_read,
                lifetime_write,
            ):
                if fd != -1:
                    os.close(fd)


def open_consent(url: str) -> None:
    """Open a run's consent page in the user's browser, from the bridge."""
    webbrowser.open(url)


def _consent_url(event: dict[str, object]) -> str:
    """The consent page a worker asked the bridge to open.

    >>> _consent_url({"url": "https://id.example/authorize?state=s"})
    'https://id.example/authorize?state=s'
    >>> _consent_url({"url": "http://localhostevil.example/a"})
    Traceback (most recent call last):
    ...
    ValueError: invalid consent_url progress event
    >>> _consent_url({"url": "http://evil.example/authorize"})
    Traceback (most recent call last):
    ...
    ValueError: invalid consent_url progress event
    >>> _consent_url({"url": "file:///etc/passwd"})
    Traceback (most recent call last):
    ...
    ValueError: invalid consent_url progress event
    """
    url = event.get("url")
    loopback = (
        "http://127.0.0.1:",
        "http://127.0.0.1/",
        "http://localhost:",
        "http://localhost/",
    )
    if not isinstance(url, str) or not url.startswith(("https://", *loopback)):
        raise ValueError("invalid consent_url progress event")
    return url


def _handoff(event: dict[str, object]) -> dict[str, Any]:
    """A consent flow the worker handed over, checked before it is trusted.

    >>> _handoff({"handoff": {"service": "notes", "scope": "read",
    ...     "state": "s", "grant": "g", "wanted": ["read"]}})["service"]
    'notes'
    """
    detail = event.get("handoff")
    if not isinstance(detail, dict):
        raise ValueError("invalid consent_pending progress event")
    Handoff.from_dict(detail)  # refuses unknown or missing fields
    return detail


def _linger(
    callback: socket.socket, handoffs: list[dict[str, Any]], trusted: list[Path]
) -> None:
    """Finish handed-over consent on the bridge, after the run returned.

    Services resolve only against the run's own trusted roots.
    """
    try:
        results = linger(callback, handoffs, trusted)
    except Exception as exc:
        # A background thread: report, since nothing else would.
        print(f"clauz3: late consent could not be finished: {exc}", file=sys.stderr)
        return
    for service, outcome in results:
        print(f"clauz3: {service} consent: {outcome}", file=sys.stderr)


def _not_connected(event: dict[str, object]) -> dict[str, str]:
    """The service and scope a run needs, from the worker's progress event.

    >>> _not_connected({"not_connected": {"error": "not_connected",
    ...     "service": "notes", "scope": "read", "title": "Notes"}})["scope"]
    'read'
    """
    detail = event.get("not_connected")
    keys = ("error", "service", "scope", "title")
    if not isinstance(detail, dict) or not all(
        isinstance(detail.get(key), str) for key in keys
    ):
        raise ValueError("invalid not_connected progress event")
    return {key: str(detail[key]) for key in keys}


def _kill(process: asyncio.subprocess.Process) -> None:
    # Include children created by a trusted effect. Use a private process group
    # so cancellation cannot signal the agent harness or approval service.
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
