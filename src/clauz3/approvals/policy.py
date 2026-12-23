"""Approval policies for the clauz3 approval service.

A *policy admin* — the user acting in a config role, distinct from the Trusted
Layer Engineer who writes the trusted layer — authors these rules. They let the
approval service decide a request automatically (``auto_approved`` or
``auto_rejected``) instead of always waiting for a human.

Rules are evaluated by **entailment**, not by inspecting contract text. A clause
is a contract expression (``pol.only(["bob@example.com"])``); the service asks
the prover whether the program *entails* it by conjoining the clause as an extra
``@clauz3.guarantee(...)`` and re-proving the target. This is the same
conjoin-and-prove mechanism the ``required`` coverage tier uses, so a clause
holds whenever it is logically implied by what the program proves — even if the
program never mentions that contract by name.

The two decisions are duals over the same primitive:

- ``auto_approved`` fires when the program **entails all** ``when_proven``
  clauses. An allow-list alone is unsafe (one whitelisted address emailed ten
  thousand times), so the admin makes the conjunction complete by also requiring
  the count/uniqueness contracts that bound it.
- ``auto_rejected`` fires when the program does **not** entail every
  ``unless_proven`` clause — "reject unless you have proven you avoid this." A
  block-list entry ``pol.recipient_at_most("ceo@example.com", 0)`` rejects any
  program that cannot prove the CEO is never emailed, including one that reaches
  a data-dependent recipient under weak guarantees.

An ``auto_approved`` rule may also list ``within``: the kinds (event classes or
effect relations) of a standing *grant*. Its clauses then constrain those kinds,
and the service adds one more obligation, that the program makes no trusted
call outside them (:class:`clauz3.events.Complement`). That is what lets the
rule approve programs other than the one its author had in mind: a program
that also books a court cannot reuse a grant for email. If the kinds include an
event class, a clause may not read ``effect(f)`` for a function ``f`` that
performs it: such a clause would not constrain a tool installed later, so the
rule does not fire. A rule without
``within`` still works, with a load-time warning, and approves any program
that entails its clauses whatever else it does. See "Grants" in
``docs/design/rule-language.md``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from clauz3.approvals.asker import ASKER_KINDS, asker_kind
from clauz3.approvals.authority import ApprovedLayer, authorize_layer
from clauz3.approvals.decisions import (
    AUTO_DECISIONS,
    Decision,
    UnknownDecisionError,
    parse_decision,
)
from clauz3.prover import (
    ProverConfigError,
    _selected_layer_context,
    prove_text,
    validate_module_level,
    validate_untrusted_source,
)

_CLAUSE_KEY = {
    Decision.AUTO_APPROVED: "when_proven",
    Decision.AUTO_REJECTED: "unless_proven",
}
_RULE_KEYS = {"name", "decision", "reason", "asker", "within", *_CLAUSE_KEY.values()}


class ApprovalPolicyError(Exception):
    """The approval policy file is missing required fields or malformed."""


@dataclass(frozen=True)
class Rule:
    name: str
    decision: Decision  # one of AUTO_DECISIONS
    clauses: tuple[str, ...]  # contract expressions to test for entailment
    reason: str | None = None
    # When set, the rule applies only to requests whose host-attested asker is
    # one of these kinds (clauz3.approvals.asker). For a request without one, an
    # approval rule never applies and a denial always does (_asker_applies).
    askers: tuple[str, ...] | None = None
    # The kinds of a standing grant, as ``alias.Name`` through the policy's
    # imports: the program must also make no call outside them. ``None`` for a
    # rule that is not a grant (every deny rule, and a legacy permit rule).
    within: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "decision", parse_decision(self.decision, allowed=AUTO_DECISIONS)
        )


@dataclass(frozen=True)
class ApprovalPolicy:
    # (alias, dotted module) pairs the clause expressions resolve through
    imports: tuple[tuple[str, str], ...]
    rules: tuple[Rule, ...]
    # (absolute path, sha256) of every file the policy was loaded from: the
    # policy file itself first, then any fact files a ``.rules`` policy read.
    # Paths are as given, not resolved, so a repointed symlink is a change.
    # Empty for a policy built from data in memory.
    sources: tuple[tuple[Path, str], ...] = ()

    def warnings(self) -> list[str]:
        """What the policy admin should know about rules that still load.

        >>> rule = Rule("mail", Decision.AUTO_APPROVED, ("m.only(['pat@x'])",))
        >>> for warning in ApprovalPolicy((), (rule,)).warnings():
        ...     print(warning)  # doctest: +NORMALIZE_WHITESPACE
        permit rule 'mail' has no 'within' kinds: it approves any program that
        proves its clauses, whatever else the program does
        >>> ApprovalPolicy((), (replace(rule, within=("m.Email",)),)).warnings()
        []

        A rule file's permit grounds to one rule per binding, named
        ``mail[A='pat@x']``; it is warned about once, by its own name:

        >>> pat, sam = (replace(rule, name=f"mail[A='{a}']") for a in "ps")
        >>> len(ApprovalPolicy((), (pat, sam)).warnings())
        1
        """
        names = dict.fromkeys(
            rule.name.split("[")[0]
            for rule in self.rules
            if rule.decision.approved and rule.within is None
        )
        return [
            f"permit rule {name!r} has no 'within' kinds: it approves any "
            "program that proves its clauses, whatever else the program does"
            for name in names
        ]


@dataclass(frozen=True)
class PolicyDecision:
    decision: Decision  # one of AUTO_DECISIONS
    rule: str
    reason: str | None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "decision", parse_decision(self.decision, allowed=AUTO_DECISIONS)
        )


def load_approval_policy(path: Path) -> ApprovalPolicy:
    """Load an approval policy authored by the policy admin.

    A ``.rules`` file is the Datalog-style rule language of
    :mod:`clauz3.approvals.rules`, compiled to this module's ground form; any
    other file is JSON.
    """

    # Imported here because the rule language builds on this module.
    from clauz3.approvals.rules import RULES_SUFFIX, load_rule_policy

    if path.suffix.lower() == RULES_SUFFIX:
        return _warned(load_rule_policy(path))
    try:
        data = path.read_bytes()
        raw = json.loads(data)
    except FileNotFoundError as exc:
        raise ApprovalPolicyError(f"approval policy not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ApprovalPolicyError(f"invalid approval policy {path}: {exc}") from exc
    return _warned(
        replace(
            approval_policy_from_dict(raw),
            sources=((path.absolute(), hashlib.sha256(data).hexdigest()),),
        )
    )


def _warned(policy: ApprovalPolicy) -> ApprovalPolicy:
    for warning in policy.warnings():
        print(f"approval policy: warning: {warning}", file=sys.stderr)
    return policy


def check_policy_unchanged(policy: ApprovalPolicy) -> None:
    """Refuse a policy whose files changed after it was loaded.

    A ``.rules`` policy is grounded against its fact files once, at load time.
    A long-running service calls this before each decision, so it never
    decides against a snapshot that no longer matches the files on disk. It
    does not reload: the policy and its data are approval authority, and a
    change takes effect only when the operator restarts the service, as it
    would for a new session.
    """
    changed = [
        str(path)
        for path, digest in policy.sources
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    ]
    if changed:
        raise ApprovalPolicyError(
            "approval policy changed since it was loaded: "
            + ", ".join(changed)
            + "; restart the approval service to load it"
        )


def approval_policy_from_dict(data: object) -> ApprovalPolicy:
    """Build an ``ApprovalPolicy`` from already-parsed JSON data."""

    if not isinstance(data, dict):
        raise ApprovalPolicyError("approval policy must be a JSON object")
    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ApprovalPolicyError("approval policy 'rules' must be a list")
    imports = _imports_from_dict(data.get("imports", {}))
    rules = tuple(_rule_from_dict(item) for item in raw_rules)
    aliases = {alias for alias, _ in imports}
    for rule in rules:
        for kind in rule.within or ():
            if kind.partition(".")[0] not in aliases:
                raise ApprovalPolicyError(
                    f"rule {rule.name!r} 'within' kind {kind!r} has no import alias"
                )
    return ApprovalPolicy(imports=imports, rules=rules)


def evaluate_policy(
    policy: ApprovalPolicy,
    request: object,
    *,
    authorized_layers: Sequence[ApprovedLayer] = (),
) -> PolicyDecision | None:
    """Return an auto-decision for a request, or ``None`` to ask a human.

    Deny wins: every ``auto_rejected`` rule is evaluated before any
    ``auto_approved`` rule, so an allow-list cannot override a block-list. A
    rule whose entailment cannot be evaluated (a bad expression, a prover
    error) does not fire. If it is a deny rule, no permit rule is tried either,
    so the request falls through to a human rather than being auto-approved past
    a block-list it might have broken.

    ``request["asker"]``, which rules with ``asker`` select on, must be the
    host-attested asker (clauz3.approvals.asker), never the submitter's
    payload: the approval service drops a submitted one before calling this.

    The operator must configure ``authorized_layers`` independently of requests.
    An unauthorized selection raises ``ApprovalAuthorizationError`` before any
    layer is loaded; it must not fall through to a human approval.
    """

    if not isinstance(request, dict):
        return None
    program = request.get("program")
    if not isinstance(program, str) or not program:
        return None
    raw_target = request.get("target")
    target = raw_target if isinstance(raw_target, str) and raw_target else "main"
    layer = authorize_layer(request, authorized_layers=authorized_layers)
    trusted_roots = list(layer.trusted_roots)
    import_roots = list(layer.import_roots)

    try:
        with _selected_layer_context(trusted_roots, import_roots):
            return _evaluate_rules(
                policy,
                program,
                target,
                trusted_roots,
                import_roots,
                asker=asker_kind(request),
            )
    except ProverConfigError as exc:
        print(
            f"approval policy: could not select trusted layer: {exc}", file=sys.stderr
        )
        return None


def _evaluate_rules(
    policy: ApprovalPolicy,
    program: str,
    target: str,
    trusted_roots: list[Path],
    import_roots: list[Path],
    *,
    asker: str | None = None,
) -> PolicyDecision | None:
    for wanted in (Decision.AUTO_REJECTED, Decision.AUTO_APPROVED):
        undetermined = False
        for rule in policy.rules:
            if rule.decision != wanted:
                continue
            if rule.askers is not None and not _asker_applies(
                rule.askers, asker, deny=wanted is Decision.AUTO_REJECTED
            ):
                continue
            entailed = _entails_all(
                program=program,
                clauses=rule.clauses,
                imports=policy.imports,
                target=target,
                trusted_roots=trusted_roots,
                import_roots=import_roots,
                within=rule.within,
            )
            if entailed is None:
                undetermined = True
                continue
            fires = entailed if rule.decision.approved else not entailed
            if fires:
                return PolicyDecision(
                    decision=rule.decision,
                    rule=rule.name,
                    reason=rule.reason,
                )
        # A deny rule that could not be evaluated might have fired, so no
        # permit may override it: the request goes to a human.
        if undetermined and wanted is Decision.AUTO_REJECTED:
            return None
    return None


def _entails_all(
    *,
    program: str,
    clauses: tuple[str, ...],
    imports: tuple[tuple[str, str], ...],
    target: str,
    trusted_roots: list[Path],
    import_roots: list[Path],
    within: tuple[str, ...] | None = None,
) -> bool | None:
    """Whether ``program`` entails every clause, or ``None`` if undeterminable.

    Entailment of a conjunction is entailment of each conjunct, so all clauses
    are conjoined and the target is proved once. With ``within`` kinds, the
    same proof also has to show that no call falls outside them.
    """

    try:
        with _selected_layer_context(trusted_roots, import_roots):
            # Issue #100: this reaches prove_text without run's preflight.
            # Validate the original source before rewriting it or taking the
            # empty-clause shortcut. Module loading also needs the import lock.
            validate_untrusted_source(
                source=program, path=Path("<approval-policy>"), target=target
            )
            validate_module_level(
                program,
                source_name="<approval-policy>",
                trusted_roots=trusted_roots,
                import_paths=import_roots,
            )
            if not clauses and within is None:
                return True
            augmented = _conjoin(
                program,
                clauses=clauses,
                imports=imports,
                target=target,
            )
            proofs = prove_text(
                augmented,
                target=target,
                import_paths=import_roots,
                trusted_roots=trusted_roots,
                source_name="<approval-policy>",
                grant=None if within is None else _grant_names(within, imports),
                grant_clauses=clauses,
            )
    except Exception as exc:
        print(
            f"approval policy: could not evaluate {clauses}: {exc}",
            file=sys.stderr,
        )
        return None
    if not proofs:
        return None
    return all(result.ok for result in proofs)


def _grant_names(
    within: tuple[str, ...], imports: tuple[tuple[str, str], ...]
) -> list[str]:
    """Expand ``alias.Name`` kinds to the ``module.Name`` the prover resolves.

    >>> _grant_names(("t.Book",), (("t", "cz3tools.tennis.trusted.contracts"),))
    ['cz3tools.tennis.trusted.contracts.Book']
    """
    modules = dict(imports)
    names = []
    for kind in within:
        alias, _, attribute = kind.partition(".")
        names.append(f"{modules[alias]}.{attribute}")
    return names


def _conjoin(
    program: str,
    *,
    clauses: tuple[str, ...],
    imports: tuple[tuple[str, str], ...],
    target: str,
) -> str:
    """Add ``@clauz3.guarantee(<clause>)`` decorators to the target function.

    They come first, in order: ``prove_text(grant_clauses=...)`` relies on it.

    Policy aliases are rewritten to collision-proof internal names so a clause
    cannot be captured by a same-named binding in the agent's program.
    """

    tree = ast.parse(program)
    alias_map = {
        alias: f"_clauz3_pol_{index}" for index, (alias, _) in enumerate(imports)
    }
    rewriter = _AliasRewriter(alias_map)

    found = False
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == target:
            node.decorator_list[0:0] = [
                _guarantee_call(rewriter.visit(ast.parse(clause, mode="eval").body))
                for clause in clauses
            ]
            found = True
            break
    if not found:
        raise ApprovalPolicyError(f"target {target!r} not found in program")

    statements: list[ast.stmt] = [ast.Import(names=[ast.alias(name="clauz3")])]
    statements += [
        ast.Import(names=[ast.alias(name=module, asname=alias_map[alias])])
        for alias, module in imports
    ]
    tree.body[0:0] = statements
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


class _AliasRewriter(ast.NodeTransformer):
    def __init__(self, mapping: dict[str, str]) -> None:
        self._mapping = mapping

    def visit_Name(self, node: ast.Name) -> ast.expr:
        renamed = self._mapping.get(node.id)
        if renamed is None:
            return node
        return ast.copy_location(ast.Name(id=renamed, ctx=node.ctx), node)


def _guarantee_call(expr: ast.expr) -> ast.expr:
    return ast.Call(
        func=ast.Attribute(
            value=ast.Name(id="clauz3", ctx=ast.Load()),
            attr="guarantee",
            ctx=ast.Load(),
        ),
        args=[expr],
        keywords=[],
    )


def _imports_from_dict(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict):
        raise ApprovalPolicyError("approval policy 'imports' must be an object")
    imports: list[tuple[str, str]] = []
    for alias, module in value.items():
        if not isinstance(alias, str) or not alias.isidentifier():
            raise ApprovalPolicyError(f"import alias {alias!r} must be an identifier")
        if not isinstance(module, str) or not module:
            raise ApprovalPolicyError(f"import {alias!r} must map to a module string")
        imports.append((alias, module))
    return tuple(imports)


def _rule_from_dict(item: object) -> Rule:
    if not isinstance(item, dict):
        raise ApprovalPolicyError("each rule must be a JSON object")
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise ApprovalPolicyError("each rule must have a non-empty 'name'")
    # A misspelled key that narrows a rule (such as 'askers') must not be
    # ignored: the rule would then apply to every request.
    unknown = set(item) - _RULE_KEYS
    if unknown:
        raise ApprovalPolicyError(
            f"rule {name!r} has unknown keys: {', '.join(sorted(unknown))}"
        )
    try:
        decision = parse_decision(item.get("decision"), allowed=AUTO_DECISIONS)
    except UnknownDecisionError as exc:
        raise ApprovalPolicyError(f"rule {name!r}: {exc}") from exc
    key = _CLAUSE_KEY[decision]
    raw_clauses = item.get(key)
    if not isinstance(raw_clauses, list) or not raw_clauses:
        raise ApprovalPolicyError(
            f"rule {name!r} ({decision}) must have a non-empty {key!r} list",
        )
    reason = item.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise ApprovalPolicyError(f"rule {name!r} 'reason' must be a string")
    return Rule(
        name=name,
        decision=decision,
        clauses=tuple(_clause(name, raw) for raw in raw_clauses),
        reason=reason,
        askers=_askers(name, item.get("asker")),
        within=_within(name, decision, item.get("within")),
    )


def _within(
    rule_name: str, decision: Decision, value: object
) -> tuple[str, ...] | None:
    """A permit rule's grant kinds, each ``alias.Name``; ``None`` when absent.

    A deny rule cannot have them: a grant says what a program may do, and a
    deny rule's ``unless_proven`` already says what it must not.

    >>> _within("r", Decision.AUTO_APPROVED, ["mail.Email", "cal.Book"])
    ('mail.Email', 'cal.Book')
    >>> _within("r", Decision.AUTO_APPROVED, None) is None
    True
    """
    if value is None:
        return None
    if not decision.approved:
        raise ApprovalPolicyError(f"rule {rule_name!r}: only a permit has 'within'")
    if not isinstance(value, list) or not all(
        isinstance(kind, str) and _KIND.fullmatch(kind) for kind in value
    ):
        raise ApprovalPolicyError(
            f"rule {rule_name!r} 'within' must be a list of 'alias.Name' kinds"
        )
    return tuple(value)


#: A grant kind: an import alias and one attribute of that module.
_KIND = re.compile(r"[A-Za-z_]\w*\.[A-Za-z_]\w*")


def _asker_applies(askers: tuple[str, ...], asker: str | None, *, deny: bool) -> bool:
    """Whether an asker-scoped rule applies to a request's attested asker kind.

    An approval needs the asker attested and listed. A denial applies unless the
    asker is attested and not listed, so an unattested request (one submitted
    after the host cleared the asker) cannot slip past a deny rule: deny wins.

    >>> [_asker_applies(("bot",), None, deny=deny) for deny in (False, True)]
    [False, True]
    >>> _asker_applies(("bot",), "owner", deny=True)
    False
    """
    if asker is None:
        return deny
    return asker in askers


def _askers(rule_name: str, value: object) -> tuple[str, ...] | None:
    """A rule's ``asker``: one kind or a list of kinds, or absent for any request.

    >>> _askers("r", ["member", "bot"]), _askers("r", "owner"), _askers("r", None)
    (('member', 'bot'), ('owner',), None)
    """
    if value is None:
        return None
    kinds = [value] if isinstance(value, str) else value
    if (
        not isinstance(kinds, list)
        or not kinds
        or any(kind not in ASKER_KINDS for kind in kinds)
    ):
        raise ApprovalPolicyError(
            f"rule {rule_name!r} 'asker' must be one or more of "
            f"{', '.join(ASKER_KINDS)}"
        )
    return tuple(kinds)


def _clause(rule_name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApprovalPolicyError(f"rule {rule_name!r} clauses must be expressions")
    try:
        ast.parse(value, mode="eval")
    except SyntaxError as exc:
        raise ApprovalPolicyError(
            f"rule {rule_name!r} clause {value!r} is not a valid expression: {exc}",
        ) from exc
    return value


def auto_approval_response(
    *,
    request_id: str,
    decision: PolicyDecision,
) -> dict[str, object]:
    """Build the approval response the service records for an auto-decision."""

    response: dict[str, object] = {
        "decision": decision.decision.value,
        "request_id": request_id,
    }
    if decision.reason:
        response["feedback"] = decision.reason
    if decision.decision.approved:
        response["receipt"] = f"auto-{request_id}"
    return response
