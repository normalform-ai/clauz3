"""Owned run worker: progress uses a private FD, never program stdout.

The proof's deadline is CPU time (``argv[2]`` seconds of this process's
:func:`time.process_time`, startup included), so a loaded machine slows a
proof without refusing it. The supervising parent keeps a larger wall-clock
backstop and is still the only party that can release the approval gate.

The parent also holds a second gate at ``executing``, after the receipt is
verified and before any effect runs. Both gated events carry the files under
the project that this process has imported, so a workspace-edit session can
refuse trusted code loaded from paths the agent may edit.
"""

import json
import os
import signal
import sys
import threading
import time

# clauz3 itself loads before the guard; guard_imports checks every module
# loaded so far as the guard would have.
from clauz3.auth.consent import CALLBACK_FD_ENV
from clauz3.cli import main
from clauz3.diagnostics.proof import (
    DEADLINE_EXCEEDED,
    HEARTBEAT,
    Monitor,
    ProofDeadlineExceeded,
    monitoring,
)
from clauz3.sessions.protected import (
    SNAPSHOT_ENV,
    ImportGuard,
    Snapshot,
    environment_problem,
)


def project_modules(project: str) -> list[str]:
    """Real paths of imported module files inside ``project``, relative to it."""
    root = os.path.realpath(project)
    found = set()
    for module in list(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if not isinstance(origin, str):
            continue
        # Deleted files count too: they were imported from the project.
        real = os.path.realpath(origin)
        if os.path.commonpath([root, real]) == root:
            found.add(os.path.relpath(real, root))
    return sorted(found)


#: How often the CPU watchdog samples, in seconds.
WATCH_INTERVAL = 0.1
#: How often the watchdog reports CPU time to the supervisor, in seconds.
HEARTBEAT_INTERVAL = 1.0


def guard_imports() -> str:
    """In a workspace-edit session, refuse unprotected project imports.

    Runs before the proof imports anything. The modules already loaded (this
    worker and clauz3 itself) are checked as the guard would have, and the
    interpreter must live outside the project. Returns the project root the
    import report is relative to.
    """
    path = os.environ.get(SNAPSHOT_ENV)
    if not path:
        return os.getcwd()
    with open(path) as stream:
        snapshot = Snapshot.from_json(stream.read())
    if problem := environment_problem(snapshot.project):
        raise SystemExit(f"error: workspace edit: {problem}")
    guard = ImportGuard(snapshot)
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if isinstance(origin, str):
            guard.check(name, origin)
    sys.meta_path.insert(0, guard)
    return str(snapshot.project)


def run() -> int:
    project = guard_imports()

    descriptor = int(sys.argv[1])
    cpu_budget = float(sys.argv[2])
    gate = int(sys.argv[3])
    os.set_inheritable(gate, False)
    lifetime = int(sys.argv[4])
    os.set_inheritable(lifetime, False)

    def stop_on_disconnect() -> None:
        # The bridge owns the only write end. Even abrupt bridge termination
        # must stop this worker group, which is separate for call cancellation.
        os.read(lifetime, 1)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=stop_on_disconnect, daemon=True).start()
    # The bridge's consent callback socket must not leak into processes a
    # trusted effect starts, where it could keep the port bound.
    if callback := os.environ.get(CALLBACK_FD_ENV):
        os.set_inheritable(int(callback), False)
    # Trusted effects may launch subprocesses during execution. Those children
    # must not keep the private progress channel open after the worker exits.
    os.set_inheritable(descriptor, False)
    # Serializes progress writes with the watchdog, and makes "proof finished"
    # (asking for the gate) and "budget spent" mutually exclusive.
    lock = threading.Lock()
    # Set once the proof is over: at the gate, or when the worker returns.
    stopped = False
    with os.fdopen(descriptor, "w", buffering=1) as stream:

        def write(event: dict[str, object]) -> None:
            cpu = round(time.process_time(), 3)
            stream.write(json.dumps({**event, "cpu_seconds": cpu}) + "\n")

        def emit(event: dict[str, object]) -> None:
            nonlocal stopped
            submitting = event.get("phase") == "submitting_approval"
            executing = event.get("phase") == "executing"
            if submitting or executing:
                event = {**event, "project_modules": project_modules(project)}
            with lock:
                if submitting:
                    if time.process_time() >= cpu_budget:
                        write({"phase": DEADLINE_EXCEEDED})
                        raise ProofDeadlineExceeded(
                            "the proof used its whole CPU budget"
                        )
                    stopped = True
                write(event)
            # Only the supervising parent can release the proof deadline.
            # No HTTP request is made if it times out or disconnects.
            if submitting and os.read(gate, 1) != b"1":
                raise ProofDeadlineExceeded("proof supervisor disconnected")
            # Nothing runs until the supervisor releases execution too.
            if executing and os.read(gate, 1) != b"1":
                raise RuntimeError("the run supervisor did not release execution")

        def watch_cpu() -> None:
            # Solver checks clamp to the remaining budget themselves; this
            # also stops astroid inference or layer loading that overruns.
            last_report = 0.0
            while True:
                time.sleep(WATCH_INTERVAL)
                with lock:
                    if stopped:
                        return
                    used = time.process_time()
                    if used >= cpu_budget:
                        write({"phase": DEADLINE_EXCEEDED})
                        stream.flush()
                        os.killpg(os.getpgrp(), signal.SIGKILL)
                    if used - last_report >= HEARTBEAT_INTERVAL:
                        last_report = used
                        write({"phase": HEARTBEAT})

        threading.Thread(target=watch_cpu, daemon=True).start()
        try:
            with monitoring(Monitor(cpu_deadline=cpu_budget, emit=emit)):
                return main(sys.argv[5:])
        finally:
            # The stream closes next; the watchdog must not write to it.
            with lock:
                stopped = True


if __name__ == "__main__":
    raise SystemExit(run())
