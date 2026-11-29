"""Delegation: handing work to another agent, as an event every layer shares.

A trusted layer that hands a task to another agent (an Orca worker today;
Academy or A2A agents later) declares that its effect performs a
:class:`Delegate` event, or a subclass carrying the layer's own fields::

    class OrcaDispatch(Delegate):
        repo: str
        agent: str

A contract over ``Delegate`` then covers every layer's hand-offs. What the
receiver does afterwards is outside the proof: it acts under its own
permissions. The approval card says so with :func:`delegate_notice`, which a
layer attaches to its domain policy (``domain_policy(notice=...)``).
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

    >>> print(delegate_notice("an Orca worker"))  # doctest: +NORMALIZE_WHITESPACE
    After hand-off, an Orca worker acts under its own permissions;
    this approval does not limit what it does.
    """
    return (
        f"After hand-off, {target} acts under its own permissions; "
        "this approval does not limit what it does."
    )
