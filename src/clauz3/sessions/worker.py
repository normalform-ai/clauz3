"""Owned run worker: progress uses a private FD, never program stdout.

The proof's deadline is CPU time (``argv[2]`` seconds of this process's
:func:`time.process_time`, startup included), so a loaded machine slows a
proof without refusing it. The supervising parent keeps a larger wall-clock
backstop and is still the only party that can release the approval gate.
"""

import json
import os
import signal
import sys
import threading
import time

from clauz3.cli import main
from clauz3.diagnostics.proof import (
    DEADLINE_EXCEEDED,
    HEARTBEAT,
    Monitor,
    ProofDeadlineExceeded,
    monitoring,
)

#: How often the CPU watchdog samples, in seconds.
WATCH_INTERVAL = 0.1
#: How often the watchdog reports CPU time to the supervisor, in seconds.
HEARTBEAT_INTERVAL = 1.0


def run() -> int:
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
