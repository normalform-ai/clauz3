"""Orca policies, stated over the events in ``events.py``.

Hand-off contracts bound ``OrcaDispatch``: where a worker may start
(``only_hosts``, ``only_repos``, ``only_agents``), how many
(``dispatches_at_most``) and with exactly which task (``exact_task_text``).
They limit the hand-off only. After it, the worker acts under its own
permissions, and the approval card says so whenever ``dispatch`` is used.

Protocol contracts bound a restricted worker's mail to its coordinator.
``only_to_coordinator`` is the routine one: every message the program sends
is this worker's own mail to the coordinator of its own task, and it starts,
denies or mails nothing else. An approval policy can auto-approve it together
with ``protocol_messages_at_most`` (see the library's
``worker-approval-policy.json``).
"""

from cz3tools.orca.trusted.events import (
    CoordinatorMessage,
    OrcaDeny,
    OrcaDispatch,
    OrcaInspect,
    Question,
    Reply,
    Report,
    WorkerDone,
)

from clauz3.spec import ConjunctionSpec, ContractSpec, contract
from clauz3.spec import no_guarantees as core_no_guarantees


@contract(description="No restrictions are imposed on Orca tools.")
def no_guarantees() -> ContractSpec:
    """Make no guarantees about Orca tools."""
    return core_no_guarantees()


# -- hand-off -------------------------------------------------------------------


@contract(description="No Orca worker is started.")
def no_dispatch() -> ContractSpec:
    """Guarantee the program hands no task to an Orca worker."""
    return OrcaDispatch.empty()


@contract(description="Orca workers start only on these hosts: {hosts}.")
def only_hosts(hosts: list[str]) -> ContractSpec:
    """Guarantee every worker starts on one of ``hosts``.

    A host is ``local`` or the name of a saved, paired Orca environment.
    """
    return OrcaDispatch.all(lambda e: e.target in hosts)


@contract(description="Orca workers start only in these repositories: {repos}.")
def only_repos(repos: list[str]) -> ContractSpec:
    """Guarantee every worker starts in one of ``repos`` (Orca repo selectors).

    The comparison is exact: write each selector as the program does, e.g.
    ``id:abc123`` or ``name:clauz3``.
    """
    return OrcaDispatch.all(lambda e: e.repo in repos)


@contract(description="Orca workers run only these agents: {agents}.")
def only_agents(agents: list[str]) -> ContractSpec:
    """Guarantee every worker runs one of ``agents`` (``claude``, ``codex``...)."""
    return OrcaDispatch.all(lambda e: e.agent in agents)


@contract(description="At most {count} Orca workers are started.")
def dispatches_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` workers are started.

    The count is per run of the program: running it again starts more.
    """
    return OrcaDispatch.count() <= count


@contract(description="Every Orca worker is given exactly this task: {text}")
def exact_task_text(text: str) -> ContractSpec:
    """Guarantee every worker's task is exactly ``text``.

    Write ``text`` as a literal so the approval card shows it verbatim: the
    task is then what the person approved, character for character.
    """
    return OrcaDispatch.all(lambda e: e.task_text == text)


@contract(description="No Orca worker's permission prompt is denied.")
def no_denials() -> ContractSpec:
    """Guarantee the program refuses no worker permission prompt."""
    return OrcaDeny.empty()


@contract(description="No Orca worker's state, output or result is read.")
def no_inspection() -> ContractSpec:
    """Guarantee no ``status``, ``read_output`` or ``read_result`` call.

    A worker reading its own task with ``read_task`` is still allowed.
    """
    return OrcaInspect.empty()


@contract(
    description=(
        "Orca tools only look at workers and tasks: no worker is started, no "
        "permission prompt is denied, and no message is sent."
    )
)
def read_only() -> ContractSpec:
    """Guarantee the program only inspects workers and reads its own task."""
    return ConjunctionSpec(
        (OrcaDispatch.empty(), OrcaDeny.empty(), CoordinatorMessage.empty())
    )


# -- worker protocol --------------------------------------------------------------


@contract(
    description=(
        "Orca messages go only to the coordinator of this worker's own task; "
        "no Orca worker is started and no permission prompt is denied."
    )
)
def only_to_coordinator() -> ContractSpec:
    """Guarantee every Orca message is this worker's mail to its own coordinator.

    The protocol tools never name a recipient: Orca delivers a worker's mail
    to the coordinator that dispatched it, the tools check at run time that
    the task and dispatch are the calling worker's own, and
    ``reply_to_coordinator`` refuses a message that is not from that
    coordinator. So the contract only has to rule out the tools that reach
    anyone else: starting workers and denying their prompts.
    """
    return ConjunctionSpec((OrcaDispatch.empty(), OrcaDeny.empty()))


@contract(description="Orca messages name only task {task_id}, dispatch {dispatch_id}.")
def only_task(task_id: str, dispatch_id: str) -> ContractSpec:
    """Guarantee every Orca message is about this one task and dispatch."""
    return CoordinatorMessage.all(
        lambda e: e.task_id == task_id and e.dispatch_id == dispatch_id
    )


@contract(description="At most {count} messages are sent to the Orca coordinator.")
def protocol_messages_at_most(count: int) -> ContractSpec:
    """Guarantee at most ``count`` messages (worker_done included) are sent."""
    return CoordinatorMessage.count() <= count


@contract(description="Orca reports are only of these types: {types}.")
def only_report_types(types: list[str]) -> ContractSpec:
    """Guarantee every ``report_to_coordinator`` message has a type in ``types``."""
    return Report.all(lambda e: e.msg_type in types)


@contract(description="The worker asks its coordinator no questions.")
def no_questions() -> ContractSpec:
    """Guarantee no ``ask_coordinator`` call, nor a ``question`` report."""
    return ConjunctionSpec(
        (Question.empty(), Report.all(lambda e: e.msg_type != "question"))
    )


@contract(description="The worker sends no worker_done.")
def no_worker_done() -> ContractSpec:
    """Guarantee the program does not report the task finished."""
    return WorkerDone.empty()


@contract(description="The worker replies to no message.")
def no_replies() -> ContractSpec:
    """Guarantee no ``reply_to_coordinator`` call."""
    return Reply.empty()
