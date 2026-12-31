"""Shared, escaped rendering of guarantees and independently verified identity."""

import re
from collections.abc import Mapping
from html import escape

COVERAGE_SEVERITY = {
    "required_gap": 3,
    "silent_gap": 2,
    "recommended_gap": 1,
    "covered": 0,
}
COVERAGE_LABEL = {
    "covered": "covered",
    "recommended_gap": "recommended gap",
    "silent_gap": "no guarantees",
    "required_gap": "required missing",
}


UNVERIFIED_NOTICE = (
    "This request could not be verified, so no library's fixed note is shown "
    "for it. If the program hands work to another agent, that agent acts under "
    "its own permissions; this approval does not limit what it does."
)


def notice_lines(record: Mapping[str, object]) -> tuple[str, list[str]] | None:
    """The heading and fixed lines of the domains a program uses, if any.

    ``create_request`` fills ``domain_notices`` from the independently
    verified coverage when the service has authorized layers, so a submitter
    can neither forge nor omit one. When verification fails or times out, or
    the request's layer is not authorized, ``UNVERIFIED_NOTICE`` is shown
    instead, so a disclosure is never silently dropped. A service with no
    authorized layers verifies nothing and shows the submitted notices under a
    "not verified" heading, as it shows the rest of coverage unverified.
    A notice shows whatever the program's guarantees say.

    >>> notice_lines({"domain_notices": ["Hands work to another agent."],
    ...                 "domain_notices_submitted": True})
    ('Beyond this approval (stated by the request, not verified)', \
['Hands work to another agent.'])
    >>> notice_lines({}) is None
    True
    """
    raw = record.get("domain_notices")
    notices = [n for n in raw if isinstance(n, str)] if isinstance(raw, list) else []
    if record.get("domain_notices_unverified") is True:
        notices.append(UNVERIFIED_NOTICE)
    if not notices:
        return None
    heading = "Beyond this approval"
    if record.get("domain_notices_submitted") is True:
        heading += " (stated by the request, not verified)"
    return heading, notices


def coverage_severity(entry: Mapping[str, object]) -> int:
    return COVERAGE_SEVERITY.get(str(entry.get("status")), 0)


def coverage_detail(entry: Mapping[str, object]) -> str:
    """Plain-text detail for one coverage entry; callers escape it.

    >>> coverage_detail({"status": "required_gap", "missing_required": ["fs"]})
    ': fs not proved'
    """
    status = str(entry.get("status"))
    if status == "silent_gap":
        return ": used, but the agent stated no guarantee about it"
    if status == "required_gap":
        missing = _strings(entry.get("missing_required"))
        return ": " + ", ".join(missing) + " not proved" if missing else ""
    if status == "recommended_gap":
        missing = _strings(entry.get("missing_recommended"))
        return ": " + ", ".join(missing) + " not stated" if missing else ""
    return ""


def _strings(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


#: What a guarantee's scope means, shown under its sentence. A guarantee
#: checked on every path, including one that stops early, has no note.
SCOPE_NOTES = {
    "completion": (
        "Holds if the run completes. A run that stops early (a call refused, "
        "a check failed) may end without it."
    ),
    "partial": (
        "Part of this holds only if the run completes. The rest also holds "
        "of a run that stops early, for what it did before it stopped."
    ),
}


def scope_note(scopes: object, expression: object) -> str | None:
    """The scope note for one guarantee, if the verified record has one.

    >>> scope_note({"home.locked()": "completion"}, "home.locked()")[:27]
    'Holds if the run completes.'
    >>> scope_note({}, "emails.only([])") is None
    True
    """
    scope = scopes.get(str(expression)) if isinstance(scopes, dict) else None
    return SCOPE_NOTES.get(scope) if isinstance(scope, str) else None


def warning_lines(record: Mapping[str, object], expression: object) -> list[str]:
    """What is easy to misread in one guarantee's values, for any card to print.

    ``create_request`` computes these from the request's own text with
    :func:`clauz3.approvals.value_warnings.value_warnings`.

    >>> warning_lines({"value_warnings": {"only('a ')": ["ends oddly"]}}, "only('a ')")
    ['Check this value: ends oddly']
    >>> warning_lines({}, "only('a')")
    []
    """
    warnings = record.get("value_warnings")
    found = warnings.get(str(expression)) if isinstance(warnings, dict) else None
    return [f"Check this value: {warning}" for warning in _strings(found)]


def render_guarantees(record: Mapping[str, object]) -> str:
    guarantees = record.get("guarantees")
    docs = record.get("contract_documentation")
    documentation = docs if isinstance(docs, dict) else {}
    generated = record.get("contract_descriptions")
    descriptions = generated if isinstance(generated, dict) else {}
    identities = record.get("contract_identities")
    identities = identities if isinstance(identities, dict) else {}
    scopes = record.get("contract_scopes")
    if not isinstance(guarantees, list) or not guarantees:
        return "<li>None declared.</li>"
    items = []
    for index, expression in enumerate(guarantees):
        original = str(expression)
        doc = documentation.get(original)
        details = descriptions.get(original)
        sentence = details.get("text") if isinstance(details, dict) else None
        raw_identity = identities.get(original)
        identity = raw_identity if isinstance(raw_identity, dict) else {}
        resolved = isinstance(identity.get("symbol"), str) and isinstance(
            identity.get("call"), str
        )
        parts = []
        if resolved:
            title = escape(
                str(identity.get("title") or identity.get("library") or "Library")
            )
            badge = {"mock": "🧪 Mock", "mixed": "🧪 Mixed"}.get(
                str(identity.get("mock"))
            )
            parts.append(
                f'<p class="contract-library">{title}'
                + (f' <span class="contract-mock">{badge}</span>' if badge else "")
                + "</p>"
            )
        call = str(identity["call"]) if resolved else original
        parts.append(f'<code class="contract-expression">{escape(call)}</code>')
        parts += [
            f'<p class="contract-warning">{escape(warning)}</p>'
            for warning in warning_lines(record, original)
        ]
        if not isinstance(sentence, str) or not sentence:
            sentence = (
                re.split(r"\n\s*\n", doc.strip(), maxsplit=1)[0]
                if isinstance(doc, str) and doc.strip()
                else None
            )
        if sentence:
            parts.append(f'<p class="contract-description">{escape(sentence)}</p>')
        if (note := scope_note(scopes, original)) is not None:
            parts.append(f'<p class="contract-scope">{escape(note)}</p>')
        if resolved:
            parts.append(
                '<p class="contract-symbol">Resolved contract: <code>'
                + escape(str(identity["symbol"]))
                + "</code></p>"
            )
        else:
            parts.append(
                '<p class="contract-identity-unavailable">'
                "Resolved identity not recorded.</p>"
            )
        expanded = []
        if resolved:
            expanded.append(
                f"<p>Original expression: <code>{escape(original)}</code></p>"
            )
            for label, key in (
                ("Library namespace", "library"),
                ("Recorded library origin", "origin"),
                ("Recorded revision", "revision"),
                ("Source file", "source_file"),
                ("Source line", "source_line"),
                ("Source file SHA-256", "source_sha256"),
                ("Verified layer SHA-256", "layer_sha256"),
            ):
                value = identity.get(key)
                if value:
                    expanded.append(
                        f'<p class="contract-provenance">{label}: '
                        f"<code>{escape(str(value))}</code></p>"
                    )
            if code := identity.get("source_code"):
                expanded.append(
                    "<p>Contract source at verification</p>"
                    f'<pre class="contract-source">{escape(str(code))}</pre>'
                )
        if isinstance(doc, str) and doc:
            expanded.append(
                '<p class="contract-documentation" style="white-space: pre-wrap">'
                + escape(doc)
                + "</p>"
            )
        if expanded:
            parts.append(
                f'<details class="contract-details" data-panel="contract-{index}">'
                "<summary>Source and documentation</summary>"
                + "".join(expanded)
                + "</details>"
            )
        items.append("<li>" + "".join(parts) + "</li>")
    return "\n".join(items)
