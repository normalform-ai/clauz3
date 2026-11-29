"""What Orca tools do: hand work to workers, inspect them, and report.

Every effect in ``effects.py`` declares the events it performs, and the
contracts in ``contracts.py`` are stated over these events::

    Delegate(target, task_text)          clauz3.delegation, shared by layers
    └── OrcaDispatch(repo, agent, placement)   a new Orca worker; target is the host
    OrcaInspect(dispatch_id)             status, output or result of a worker
    OrcaDeny(dispatch_id, prompt_id)     refuse one worker permission prompt
    TaskRead(task_id)                    this worker reads its own task
    CoordinatorMessage(task_id, dispatch_id)   mail to this worker's coordinator
    ├── Report(msg_type)                 status, question, escalation, ...
    ├── WorkerDone(outcome)              the final worker_done
    ├── Question                         orchestration ask
    └── Reply(message_id)                reply to the coordinator's message

No effect performs mail to anyone else: a ``CoordinatorMessage`` never names
a recipient, because Orca sends a worker's mail to its own coordinator, and
the effects check at run time that the task and dispatch are the calling
worker's own.
"""

from clauz3.delegation import Delegate
from clauz3.events import Event


class OrcaDispatch(Delegate):
    """A new Orca worker is started on host ``target`` with ``task_text``.

    ``target`` is ``local`` or the name of a saved, paired Orca environment.
    """

    repo: str
    agent: str
    placement: str


class OrcaInspect(Event):
    """The state or output of the worker ``dispatch_id`` is read."""

    dispatch_id: str


class OrcaDeny(Event):
    """The worker ``dispatch_id``'s permission prompt ``prompt_id`` is refused."""

    dispatch_id: str
    prompt_id: str


class TaskRead(Event):
    """The calling worker reads the spec of its own task ``task_id``."""

    task_id: str


class CoordinatorMessage(Event):
    """Mail from the worker on ``task_id``/``dispatch_id`` to its coordinator."""

    task_id: str
    dispatch_id: str


class Report(CoordinatorMessage):
    """An orchestration message of type ``msg_type`` to the coordinator."""

    msg_type: str


class WorkerDone(CoordinatorMessage):
    """The worker reports it is finished, with ``outcome``."""

    outcome: str


class Question(CoordinatorMessage):
    """The worker asks its coordinator a question."""


class Reply(CoordinatorMessage):
    """The worker replies to the coordinator's message ``message_id``."""

    message_id: str
