"""Who asked for the work a request belongs to, as the session host attests it.

A host that runs agents for more than one person (Orca's bots answer their
owner, members in Slack or Linear, automations and other bots) knows who
started each turn; the agent and its programs do not get a say. The host sets
the current asker on the approval service with its approver credential
(``POST /api/asker``); every request submitted after that carries it as a
service-set field. A submitted ``asker`` is discarded. The asker is shown on the
card, bound into the signed receipt, and policy rules can select on its kind.

>>> asker = asker_from_dict({"kind": "member", "name": "Dana", "via": "Slack #ops"})
>>> describe_asker(asker.record())
'Dana (member) via Slack #ops'
>>> asker_from_dict({"kind": "admin"})
Traceback (most recent call last):
...
ValueError: asker kind must be one of owner, member, automation, bot
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

ASKER_KINDS = ("owner", "member", "automation", "bot")
MAX_ASKER_TEXT = 200


@dataclass(frozen=True)
class Asker:
    kind: str
    name: str | None = None
    via: str | None = None

    def record(self) -> dict[str, str]:
        """The JSON form stored on requests and in receipts."""
        return {
            "kind": self.kind,
            **({"name": self.name} if self.name else {}),
            **({"via": self.via} if self.via else {}),
        }


def _text(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_ASKER_TEXT:
        raise ValueError(f"asker {field} must be a string of at most {MAX_ASKER_TEXT}")
    return value.strip() or None


def asker_from_dict(value: object) -> Asker:
    """Validate a host's asker: a known kind, and short optional name and via."""
    if not isinstance(value, Mapping):
        raise ValueError("asker must be an object")
    unknown = set(value) - {"kind", "name", "via"}
    if unknown:
        raise ValueError(f"unknown asker fields: {', '.join(sorted(unknown))}")
    kind = value.get("kind")
    if kind not in ASKER_KINDS:
        raise ValueError(f"asker kind must be one of {', '.join(ASKER_KINDS)}")
    return Asker(
        kind=str(kind),
        name=_text(value.get("name"), "name"),
        via=_text(value.get("via"), "via"),
    )


def asker_kind(request: object) -> str | None:
    """The kind of a request's attested asker, or ``None`` when none was set.

    >>> asker_kind({"asker": {"kind": "bot"}}), asker_kind({})
    ('bot', None)
    """
    asker = request.get("asker") if isinstance(request, Mapping) else None
    kind = asker.get("kind") if isinstance(asker, Mapping) else None
    return kind if isinstance(kind, str) and kind in ASKER_KINDS else None


def describe_asker(asker: object) -> str:
    """One line for a card: ``Dana (member) via Slack #ops``.

    >>> describe_asker({"kind": "owner"})
    'owner'
    """
    if not isinstance(asker, Mapping) or asker.get("kind") not in ASKER_KINDS:
        return "not attested"
    kind = str(asker["kind"])
    name = asker.get("name")
    via = asker.get("via")
    who = f"{name} ({kind})" if isinstance(name, str) and name else kind
    return f"{who} via {via}" if isinstance(via, str) and via else who
