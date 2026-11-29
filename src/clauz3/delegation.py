"""Delegation: handing work to another agent, as an event every layer shares.

A trusted layer whose effect hands a task to another agent (a coding worker,
a remote agent service, another clauz3 session) declares that the effect
performs a :class:`Delegate` event, or a subclass carrying the layer's own
fields::

    class WorkerDispatch(Delegate):
        repo: str

    @clauz3.trusted
    @performs(lambda host, repo, task: WorkerDispatch(
        target=host, task_text=task, repo=repo))
    def dispatch(host: str, repo: str, task: str) -> str: ...

A contract over ``Delegate`` then covers every layer's hand-offs, for
example ``Delegate.count() <= 1`` or
``Delegate.all(lambda e: e.task_text == "...")``.

What the receiver does afterwards is outside the proof: it acts under its own
permissions. By convention every delegating layer says so on the approval
card, with the fixed line from :func:`delegate_notice` attached to the
layer's domain policy::

    POLICY = domain_policy(
        when_used="dispatch",
        label="hand-off",
        notice=delegate_notice("the worker"),
    )

``clauz3-tools-agents`` (``cz3tools.agents.*``) is the first such layer.
"""

from clauz3.events import Event


class Delegate(Event):
    """A task handed to another agent.

    ``target`` names who receives it (a host, server or agent address) and
    ``task_text`` is exactly what the receiver is told to do.
    """

    target: str
    task_text: str


def delegate_notice(target: str) -> str:
    """The fixed approval-card line for a hand-off to ``target``.

    The wording is fixed so that every delegating layer's card says the same
    thing; ``target`` names the receiver as the person approving would.

    >>> print(delegate_notice("the worker"))  # doctest: +NORMALIZE_WHITESPACE
    After hand-off, the worker acts under its own permissions;
    this approval does not limit what it does.
    """
    return (
        f"After hand-off, {target} acts under its own permissions; "
        "this approval does not limit what it does."
    )
