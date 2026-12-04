"""Runtime path for proved and approved clauz3 programs."""

import hashlib
import os
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import astroid

from clauz3 import interp
from clauz3._vendor import deal_solver
from clauz3.approvals.client import (
    ApprovalResponse,
    ApprovalServiceError,
    configured_service_url,
    submit_approval_request,
)
from clauz3.approvals.receipts import (
    VERIFY_KEY_ENV,
    ReceiptError,
    consent_digest,
    verify_receipt,
    verifying_key,
)
from clauz3.diagnostics import proof as proof_monitor
from clauz3.guarantees import GuaranteeError, guarantee_texts
from clauz3.imports_policy import (
    DisallowedImportError,
    ImportPolicy,
    build_policy,
    validate_imports,
)
from clauz3.layer_scope import reachable_roots
from clauz3.layer_state import LayerStateError
from clauz3.libraries.layout import TOOLS_PACKAGES, LayoutError, trusted_dirs
from clauz3.policy import compute_coverage, load_domain_policies
from clauz3.prover import (
    ProofResult,
    ProverConfigError,
    _selected_layer_context,
    _trusted_layer_context,
    prove_text,
    validate_untrusted_source,
)


@dataclass(frozen=True)
class RunOutcome:
    proofs: list[ProofResult]
    approval: ApprovalResponse
    request: dict[str, object]
    #: Trusted calls the program made, in order. Observable because the
    #: interpreter owns the one hand-off to CPython.
    effects: tuple[tuple[str, tuple[Any, ...], dict[str, Any]], ...] = ()


class RunConfigError(Exception):
    """The run configuration or source program is invalid."""


class RunProgramError(Exception):
    """A proved, approved program failed while running.

    Distinct from :class:`RunConfigError`: the source was valid and the proof
    covered it, but the program raised, failed an assertion, or exhausted the
    interpreter's step budget.
    """


class RunProofError(Exception):
    """The source program did not prove."""

    def __init__(self, proofs: list[ProofResult]) -> None:
        super().__init__("program did not prove")
        self.proofs = proofs


class ApprovalDeniedError(Exception):
    """The approval service did not approve execution."""

    def __init__(self, response: ApprovalResponse) -> None:
        super().__init__(response.decision)
        self.response = response


def discover_trusted_roots(*, import_roots: Iterable[Path]) -> list[Path]:
    """Discover default trusted roots such as cz3tools/email/trusted.

    Domains may be org-namespaced, as in ``cz3tools/acme/lims/trusted``. Each
    import root's ``cz3tools/`` (and legacy ``tools/``) is walked with
    :func:`clauz3.libraries.layout.trusted_dirs`, the rule ``clauz3 install``
    uses, so whatever install copies is found here and nothing else is.

    Import roots are taken literally, like everywhere else in the library API;
    pass ``expand_import_roots([project])`` to include the project's installed
    libraries under ``.clauz3/cz3tools``.
    """

    roots: list[Path] = []
    seen: set[Path] = set()
    seen_domains: dict[str, Path] = {}
    for import_root in import_roots:
        for pkg in TOOLS_PACKAGES:
            tools_root = Path(import_root) / pkg
            for candidate in trusted_dirs(tools_root):
                resolved = candidate.resolve()
                if resolved in seen:
                    continue
                domain = candidate.parent.relative_to(tools_root).as_posix()
                if domain in seen_domains:
                    prev_tools = seen_domains[domain]
                    raise LayoutError(
                        f"{domain} provided by both {prev_tools} and {tools_root}; "
                        "keep one copy"
                    )
                seen.add(resolved)
                seen_domains[domain] = tools_root
                roots.append(candidate)
    return roots


def run_source(
    source: str,
    *,
    source_name: str,
    trusted_roots: Iterable[Path],
    import_roots: Iterable[Path],
    target: str = "main",
    approval_service_url: str | None = None,
    approval_timeout: float | None = None,
    extra_allowed_imports: Iterable[str] = (),
    step_budget: int = interp.DEFAULT_STEP_BUDGET,
    effect_log: list[interp.Effect] | None = None,
) -> RunOutcome:
    """Prove, request approval for, and execute an inline program.

    ``effect_log``, when given, receives each trusted call as the program makes
    it -- the only record of what fired when the run then fails.
    """

    if step_budget < 1:
        # A budget that can never run anything would otherwise prove, request
        # approval, consume the single-use receipt nonce and abort on the
        # first step.
        raise RunConfigError(f"step budget must be at least 1, got {step_budget}")
    proof_monitor.phase("checking")
    import_root_list = [Path(path) for path in import_roots]
    authorized_roots = [Path(path) for path in trusted_roots]
    extra_allowed_list = list(extra_allowed_imports)
    # Prove, cover and execute against the roots this program can reach; the
    # approval request still names the operator's full layer. See layer_scope.
    trusted_root_list = reachable_roots(
        source, trusted_roots=authorized_roots, import_roots=import_root_list
    )
    policy = build_policy(
        trusted_roots=trusted_root_list,
        import_roots=import_root_list,
        extra_allowed=extra_allowed_list,
    )
    # This source-only validation uses no selected module state. Keep its
    # established public ProverConfigError before translating loader errors.
    _validate_runtime_source(
        source=source, source_name=source_name, policy=policy, target=target
    )
    try:
        with _selected_layer_context(trusted_root_list, import_root_list) as layer:
            _preflight_structure(
                source=source,
                source_name=source_name,
                target=target,
                policy=policy,
                import_roots=import_root_list,
            )

            proof_monitor.phase("proving", description="constructing proof obligations")
            proofs = prove_text(
                source,
                target=target,
                import_paths=import_root_list,
                trusted_roots=trusted_root_list,
                source_name=source_name,
                extra_allowed_imports=extra_allowed_list,
            )
            if not proofs:
                raise RunConfigError(f"no theorem found for target {target!r}")
            if any(
                proof.proof.conclusion != deal_solver.Conclusion.OK for proof in proofs
            ):
                raise RunProofError(proofs)

            request = build_approval_request(
                source=source,
                source_name=source_name,
                target=target,
                proofs=proofs,
                trusted_roots=trusted_root_list,
                import_roots=import_root_list,
                authorized_trusted_roots=authorized_roots,
            )
    except ProverConfigError as exc:
        raise RunConfigError(_with_source(source_name, exc)) from exc
    service_url = approval_service_url or configured_service_url()
    if service_url is None:
        raise ApprovalServiceError(
            "no approval service configured; set CLAUZ3_APPROVAL_SERVICE",
        )
    proof_monitor.solver_timeout_ms(5000)
    proof_monitor.phase("submitting_approval", request_id=str(request["request_id"]))
    if approval_timeout is None:
        approval = submit_approval_request(service_url, request)
    else:
        approval = submit_approval_request(
            service_url,
            request,
            timeout=approval_timeout,
        )
    if not approval.approved:
        raise ApprovalDeniedError(approval)
    if not approval.receipt:
        raise ApprovalServiceError("approval response did not include a receipt")

    try:
        with layer.activate():
            _verify_receipt_or_refuse(approval=approval, source=source, request=request)

            proof_monitor.phase("executing")
            effects = _execute_source(
                source,
                source_name=source_name,
                target=target,
                import_roots=import_root_list,
                request_id=str(request["request_id"]),
                receipt=approval.receipt,
                policy=policy,
                step_budget=step_budget,
                effect_log=effect_log,
            )
    except LayerStateError as exc:
        raise RunConfigError(_with_source(source_name, exc)) from exc
    return RunOutcome(
        proofs=proofs,
        approval=approval,
        request=request,
        effects=effects,
    )


def _verify_receipt_or_refuse(
    *,
    approval: ApprovalResponse,
    source: str,
    request: Mapping[str, object],
) -> None:
    """Fail closed: refuse to run unless the receipt verifies for *this* run.

    Unlike a key that merely *enables* verification when set, the absence of a
    verifying key here is a hard refusal — otherwise an agent that can keep the
    key unset (the #69 threat model) disables the gate entirely. The receipt is
    checked against the exact source about to execute and the guarantees +
    coverage the human consented to, and its nonce is consumed for single-use.
    """

    verify_key = verifying_key()
    if verify_key is None:
        raise RunConfigError(
            "refusing to run: no approval verifying key provisioned. Set "
            f"{VERIFY_KEY_ENV} to the approval service's public key.",
        )
    assert approval.receipt is not None  # guarded by the caller
    program_sha256 = hashlib.sha256(source.encode()).hexdigest()
    consent = consent_digest(
        program_sha256=program_sha256,
        guarantees=cast(Sequence[str], request.get("guarantees", [])),
        coverage=request.get("coverage"),
    )
    nonce = verify_receipt(
        verify_key_b64=verify_key,
        receipt=approval.receipt,
        request_id=str(request["request_id"]),
        program_sha256=program_sha256,
        consent_sha256=consent,
        now=time.time(),
    )
    _consume_nonce(nonce)


def _consume_nonce(nonce: str) -> None:
    """Enforce single-use: reject a receipt nonce already recorded as consumed.

    Best-effort against concurrent local runs (check-then-append is not atomic);
    sufficient to stop straightforward replay of a captured receipt across
    separate ``clauz3 run`` invocations within the receipt's TTL.
    """

    store = _nonce_store()
    if store.exists() and nonce in store.read_text().splitlines():
        raise ReceiptError("approval receipt has already been used (replay)")
    store.parent.mkdir(parents=True, exist_ok=True)
    with store.open("a") as handle:
        handle.write(nonce + "\n")


def _nonce_store() -> Path:
    override = os.environ.get("CLAUZ3_CACHE")
    root = (
        Path(override).expanduser() if override else Path.home() / ".cache" / "clauz3"
    )
    return root / "consumed-receipts.txt"


def build_approval_request(
    *,
    source: str,
    source_name: str,
    target: str,
    proofs: list[ProofResult],
    trusted_roots: Iterable[Path],
    import_roots: Iterable[Path],
    authorized_trusted_roots: Iterable[Path] | None = None,
) -> dict[str, object]:
    """The approval request for a proved program.

    ``trusted_roots`` are the roots the proof loaded. The request names
    ``authorized_trusted_roots`` instead when given: the operator's complete
    layer, which the approval service matches against the layers it
    authorized, of which the loaded roots are the reachable subset
    (:func:`clauz3.layer_scope.reachable_roots`).
    """
    trusted_roots = list(trusted_roots)
    import_roots = list(import_roots)
    named_roots = (
        trusted_roots
        if authorized_trusted_roots is None
        else list(authorized_trusted_roots)
    )
    with _trusted_layer_context(trusted_roots, import_roots):
        program_hash = hashlib.sha256(source.encode()).hexdigest()
        request_id = f"clr_{program_hash[:12]}"
        guarantees = _extract_guarantees(
            source=source,
            target=target,
            source_name=source_name,
        )
        policies = load_domain_policies(
            trusted_roots=trusted_roots,
            import_roots=import_roots,
        )
        return {
            "schema_version": 1,
            "kind": "clauz3.run",
            "request_id": request_id,
            "program_sha256": program_hash,
            "source_name": source_name,
            "target": target,
            "trusted_roots": [str(path) for path in named_roots],
            "import_roots": [str(path) for path in import_roots],
            "guarantees": guarantees,
            "coverage": compute_coverage(
                source=source,
                guarantees=guarantees,
                policies=policies,
                target=target,
                import_roots=import_roots,
                trusted_roots=trusted_roots,
            ),
            "proofs": [
                {
                    "name": result.name,
                    "conclusion": result.proof.conclusion.value,
                    "description": result.proof.description,
                }
                for result in proofs
            ],
            "program": source,
        }


def _extract_guarantees(*, source: str, target: str, source_name: str) -> list[str]:
    """The guarantees the human is asked to consent to.

    Shares one grammar checker with ``prove_text`` so the request can never
    carry a guarantee the prover would have refused -- nor silently drop one
    the prover read.
    """

    try:
        return guarantee_texts(source=source, target=target, source_name=source_name)
    except GuaranteeError as exc:
        raise RunConfigError(str(exc)) from exc


def _validate_runtime_source(
    *,
    source: str,
    source_name: str,
    policy: ImportPolicy,
    target: str = "main",
) -> None:
    """Pre-flight checks that are not the interpreter's job.

    Everything this used to do about *containment* is gone. The program is no
    longer handed to CPython, so there is nothing to fence off: no forbidden
    builtin list, no forbidden attribute list, no module-level validator, no
    AST rewrite. ``clauz3.interp`` cannot execute a construct outside the proved
    subset because it has no handler for one, and the soundness rules that used
    to live here -- module level is declarations only, assignment values and
    targets and defaults must be inert -- are enforced by ``_exec_module`` and
    ``_require_inert`` against the same tree the prover walked.

    What remains is genuinely prior to execution: unambiguous entry selection,
    the trusted-decorator gate (who may declare an effect), and the import
    allowlist. Both ``prove`` and ``run`` share these checks so an agent cannot
    slip past one into the other.
    """
    validate_untrusted_source(source=source, path=Path(source_name), target=target)
    try:
        validate_imports(source=source, source_name=source_name, policy=policy)
    except DisallowedImportError as exc:
        raise RunConfigError(str(exc)) from exc


def _preflight_structure(
    *,
    source: str,
    source_name: str,
    target: str,
    policy: ImportPolicy,
    import_roots: Iterable[Path],
) -> None:
    """Refuse what the interpreter would refuse, *before* the approval round trip.

    Moving the structural rules into ``interp.execute`` moved them to the end of
    the pipeline: after ``prove_text``, after the approval request, after the
    human decision, and after ``_verify_receipt_or_refuse`` consumed the
    single-use nonce. A program that proves and is then refused burns a receipt
    on a run that never happened -- and the deleted ``_validate_module_level``
    ran *before* proving. Two real cases::

        LIMIT = OTHER          # module level, non-constant: proves, then refused
        re.match("b", "bob")   # modelled by the prover, unmarshallable here

    This restores the ordering for the two classes that can be decided without
    running the program:

    1. **Module level and target resolution.** ``interp.target_node`` runs
       exactly the module body ``execute`` would -- under the same
       ``_require_inert`` gates, so nothing effectful can fire -- and resolves
       the target and binds it to the empty argument list without calling it,
       so a ``main`` that needs arguments is refused here.
    2. **Subset vocabulary.** Every node in the tree must have a handler in one
       of the two registries. This is the same fail-closed rule ``execute``
       applies, hoisted to a static walk.

    What it deliberately does *not* do is re-implement the evaluator to
    pre-decide value-dependent refusals. ``re.match`` is an ``Attribute`` node
    with a handler; only resolving it against the module's surface refuses it,
    and doing that statically would mean a second interpreter -- the thing this
    design exists to avoid. That residue still surfaces post-approval. Closing
    it properly means teaching the prover to skip on
    ``LIBRARY_RETURNS_OUTSIDE_DOMAIN``, which is a prover change and not this
    one; ``docs/todos/subset-interpreter.md`` records it as open.
    """
    import_roots = list(import_roots)
    try:
        with _selected_layer_context(policy.trusted_roots, import_roots):
            try:
                module = astroid.parse(source, path=source_name)
            except astroid.AstroidSyntaxError as exc:
                raise RunConfigError(f"{source_name}: {exc}") from exc

            _preflight_nodes(module, source_name=source_name)

            try:
                # Static target resolution binds only trusted modules whose files were
                # loaded and checked under the configured roots. A dotted-name prefix
                # alone must not let the entry import a new module outside those roots.
                import_paths = list(import_roots)
                interp.validate_import_origins(
                    source,
                    source_name=source_name,
                    policy=policy,
                    import_roots=import_paths,
                )
                with _trusted_layer_context(list(policy.trusted_roots), import_paths):
                    interp.target_node(
                        source,
                        target=target,
                        source_name=source_name,
                        policy=policy,
                        import_roots=import_paths,
                    )
            except (interp.InterpError, ImportError, ProverConfigError) as exc:
                raise RunConfigError(_with_source(source_name, exc)) from exc
    except ProverConfigError as exc:
        raise RunConfigError(_with_source(source_name, exc)) from exc


def _with_source(source_name: str, exc: Exception) -> str:
    """Prefix the source name, unless the interpreter already did.

    Interpreter messages are inconsistent about it: anything built from
    ``frame.program.source_name`` carries it, while a ``ProgramError`` from a
    ``raise`` and a ``TrustedBoundaryError`` naming a qualname do not. Prefixing
    unconditionally produced ``<stdin>: <stdin>: ...``.
    """
    text = str(exc)
    if text.startswith(f"{source_name}:"):
        return text
    return f"{source_name}: {text}"


#: Tree scaffolding that is never dispatched on: astroid attaches these as
#: children of nodes whose handlers read them **directly**, so their absence
#: from the two registries is not a subset refusal.
#:
#: Every entry has to earn its place by naming the reader, because an entry
#: that does not is a hole in the gate rather than an exemption from it. The
#: first version listed ``AssignAttr``, ``DelName`` and ``ExceptHandler``,
#: which are children of constructs the subset rejects outright (``Delete``,
#: ``Try``) and which *no* handler reads: ``def main(): obj.attr = 1`` passed
#: the pre-flight and was refused only by ``_assign_to``'s catch-all, after the
#: approval round trip and after the nonce was consumed -- the exact residue
#: this function exists to remove.
#:
#: ``Starred``, ``Slice`` and ``Keyword`` are deliberately absent: their
#: readers are position-specific, so a flat ``isinstance`` exemption is too
#: wide for them. :func:`_is_scaffolding` handles all three.
_STRUCTURAL_NODES: tuple[type[astroid.NodeNG], ...] = (
    astroid.Module,  # the tree root
    astroid.Arguments,  # read by _bind_arguments / _eval_defaults
    astroid.AssignName,  # read by _assign_to
    astroid.Comprehension,  # read by the comprehension handlers
    astroid.Decorators,  # read by _check_decorators
)


def _is_scaffolding(node: astroid.NodeNG) -> bool:
    """True when a handler reads ``node`` directly *in the position it occupies*.

    ``_unpack`` and ``_is_inert_target`` read a ``Starred`` only as an
    assignment *target* (``A, *B = (1, 2, 3)``); ``_expr_subscript`` reads a
    ``Slice`` only under a subscript being *loaded* (``xs[0:2]``); and
    ``_expr_call`` reads a ``Keyword`` only as a named argument (``f(a=1)``),
    refusing ``**`` unpacking. Exempting the three flat let ``f(*xs)``,
    ``[*xs, 1]``, ``xs[0:2] = [1, 2]`` and ``f(**d)`` through the pre-flight,
    to be refused by the interpreter after the approval round trip.

    >>> call = astroid.extract_node("f(*xs, a=1, **d)")
    >>> [_is_scaffolding(arg) for arg in call.args]
    [False]
    >>> [_is_scaffolding(keyword) for keyword in call.keywords]
    [True, False]
    >>> target = astroid.extract_node("a, *b = c").targets[0].elts[1]
    >>> _is_scaffolding(target)
    True
    >>> _is_scaffolding(astroid.extract_node("xs[0:2]").slice)
    True
    >>> _is_scaffolding(astroid.extract_node("xs[0:2] = ys").targets[0].slice)
    False
    """
    if isinstance(node, _STRUCTURAL_NODES):
        return True
    if isinstance(node, astroid.Starred):
        return node.ctx is astroid.Context.Store
    if isinstance(node, astroid.Slice):
        parent = node.parent
        return (
            isinstance(parent, astroid.Subscript) and parent.ctx is astroid.Context.Load
        )
    if isinstance(node, astroid.Keyword):
        return isinstance(node.parent, astroid.Call) and node.arg is not None
    return False


def _preflight_nodes(module: astroid.Module, *, source_name: str) -> None:
    """Refuse any node with no handler that is not scaffolding a handler reads.

    The same fail-closed rule ``interp.execute`` applies, hoisted to a static
    walk so it runs before proving and before the approval round trip.
    """
    known = interp.eval_expr.node_types | interp.eval_stmt.node_types
    for node in module.body:
        for child in (node, *node.nodes_of_class(astroid.NodeNG)):
            if type(child) in known or _is_scaffolding(child):
                continue
            raise RunConfigError(
                f"{source_name}: {type(child).__name__} is not part of the "
                "proved subset, so the program could not be run even if it proved",
            )


def _execute_source(
    source: str,
    *,
    source_name: str,
    target: str,
    import_roots: Iterable[Path],
    request_id: str,
    receipt: str,
    policy: ImportPolicy,
    step_budget: int = interp.DEFAULT_STEP_BUDGET,
    effect_log: list[interp.Effect] | None = None,
) -> tuple[tuple[str, tuple[Any, ...], dict[str, Any]], ...]:
    """Run a proved, approved program on the subset interpreter.

    This used to be ``exec(compile(module, source_name, "exec"), namespace)``
    against a filtered copy of ``builtins``. It now walks the same astroid tree
    the prover walked, over a closed value domain, so a construct outside the
    proved subset has no handler and cannot execute. See
    ``docs/todos/subset-interpreter.md``.

    Returns the trusted calls the program actually made, in order -- something
    the ``exec`` path could not observe at all.
    """
    with _temporary_environ(
        {
            "CLAUZ3_REQUEST_ID": request_id,
            "CLAUZ3_APPROVAL_RECEIPT": receipt,
        }
    ):
        try:
            outcome = interp.execute(
                source,
                source_name=source_name,
                policy=policy,
                target=target,
                import_roots=import_roots,
                step_budget=step_budget,
                effect_log=effect_log,
            )
        except interp.ProgramFault as exc:
            # Ordered before the base class on purpose. A proved, approved
            # program that raises, fails an assert, or runs out of step budget
            # is a *runtime* failure -- ``exec`` surfaced those as ordinary
            # Python exceptions and ``clauz3 run`` exited 1. Only a subset
            # violation means the source should not have been submitted.
            raise RunProgramError(_with_source(source_name, exc)) from exc
        except interp.InterpError as exc:
            raise RunConfigError(_with_source(source_name, exc)) from exc
        return outcome.effects


class _temporary_environ:
    def __init__(self, updates: Mapping[str, str]) -> None:
        self._updates = dict(updates)
        self._originals: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for key, value in self._updates.items():
            self._originals[key] = os.environ.get(key)
            os.environ[key] = value

    def __exit__(self, *_exc_info: object) -> None:
        for key, original in self._originals.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original
