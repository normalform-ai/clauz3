from __future__ import annotations

import typing

import astroid
import z3

from clauz3.diagnostics import proof as proof_monitor

from ._ast import infer
from ._context import BreakInfo, Context, ExceptionInfo, ReturnInfo
from ._context._layer import RAISE
from ._context._branch import merge_branch_layers
from ._context._trace import BOOLEAN_OPERAND, GUARDED_EXPRESSION, QUANTIFIED_LOOP_BODY
from ._eval_expr import apply_bin_op, eval_expr
from ._exceptions import UnsupportedError
from ._proxies import FuncSort, NoneSort, if_expr, or_expr, types
from ._registry import HandlersRegistry


eval_stmt: HandlersRegistry[None] = HandlersRegistry()

#: Sorts for which ``x op= y`` is exactly ``x = x op y``: none of the four has an
#: in-place operator, so the statement rebinds the name and no alias can observe
#: a change. ``list``/``set``/``dict`` mutate in place and are refused. So is
#: ``tuple``, although Python's is immutable: ``ListSort`` subclasses
#: ``VarTupleSort``, so an ``isinstance`` allow-list naming the tuple proxy would
#: admit lists with it.
IMMUTABLE_SORTS = (types.bool, types.int, types.float, types.str)


def eval_func(node: astroid.FunctionDef, ctx: Context) -> None:
    """Execute a function body in its call context."""
    if node.name in ctx.trace:
        raise UnsupportedError("recursive calls are not supported")

    with ctx.trace.guard(node.name):
        for statement in node.body:  # pragma: no cover
            eval_stmt(node=statement, ctx=ctx)


@eval_stmt.register(astroid.FunctionDef)
def eval_func_def(node: astroid.FunctionDef, ctx: Context) -> None:
    """A nested function declaration does not execute its body."""
    from ._ownership import capture_names

    capture_names(node, ctx=ctx)
    ctx.scope.set(name=node.name, value=FuncSort(node))


@eval_stmt.register(astroid.Assert)
def eval_assert(node: astroid.Assert, ctx: Context) -> None:
    assert node.test is not None, "assert without condition"
    expr = eval_expr(node=node.test, ctx=ctx)
    expr = expr.m_bool(ctx=ctx)
    expr = or_expr(ctx.interrupted, expr, ctx=ctx)
    if proof_monitor.active():
        proof_monitor.remember(
            expr.expr, **proof_monitor.location(node),
            predicate=node.test.as_string()[:300],
        )
    ctx.expected.add(expr)


@eval_stmt.register(astroid.Expr)
def eval_expr_stmt(node: astroid.Expr, ctx: Context) -> None:
    eval_expr(node=node.value, ctx=ctx)


@eval_stmt.register(astroid.Assign)
def eval_assign(node: astroid.Assign, ctx: Context) -> None:
    assert node.targets
    # Evaluate the right-hand side once: ``a = b = trusted()`` performs one
    # call, so it must record one fact and one set of obligations (#131).
    value_ref = eval_expr(node=node.value, ctx=ctx)
    for target in node.targets:
        # set item
        if isinstance(target, astroid.Subscript):
            if BOOLEAN_OPERAND in ctx.trace:
                raise UnsupportedError(
                    'subscript assignment inside a boolean operand is not supported',
                    target.as_string(),
                )
            # This direct m_setitem path bypasses Method.m_call. Refuse the
            # source-level write, not m_setitem itself: dictionary literals
            # also use that operation to construct a fresh value safely.
            if QUANTIFIED_LOOP_BODY in ctx.trace:
                raise UnsupportedError(
                    "subscript assignment inside a quantified loop is not supported",
                    target.as_string(),
                )
            if any(ctx.quantifiers):
                raise UnsupportedError('container assignment inside a symbolic loop')
            if GUARDED_EXPRESSION in ctx.trace:
                raise UnsupportedError(
                    'subscript assignment inside a guarded expression is not supported',
                    target.as_string(),
                )
            if isinstance(target.slice, astroid.Slice):
                raise UnsupportedError("cannot set item for slice")
            if not isinstance(target.value, astroid.Name):
                raise UnsupportedError(
                    "subscript assignment requires a named receiver",
                    target.as_string(),
                )
            from ._mutation_bindings import require_local_mutation_receiver

            require_local_mutation_receiver(target.value)
            key_ref = eval_expr(node=target.slice, ctx=ctx)
            target_ref = eval_expr(node=target.value, ctx=ctx)
            if isinstance(key_ref, NoneSort) or isinstance(value_ref, NoneSort):
                raise UnsupportedError('unsupported operation on None', 'item assignment')
            from ._proxies._list import TrustedStringListSort
            if isinstance(target_ref, TrustedStringListSort):
                raise UnsupportedError('cannot mutate a trusted string-list return')
            ctx.ownership.share(value_ref)
            ctx.ownership.require_write(target_ref, target.value.name, ctx=ctx)
            new_value = target_ref.m_setitem(key_ref, value_ref, ctx=ctx)
            ctx.ownership.replace(target_ref, new_value)
            ctx.scope.set(name=target.value.name, value=new_value)
            continue
        # assign to a variable
        if isinstance(target, astroid.AssignName):
            ctx.ownership.bind(target.name, value_ref, ctx=ctx)
            ctx.scope.set(name=target.name, value=value_ref)
            continue
        raise UnsupportedError("cannot assign to", type(target).__name__)


@eval_stmt.register(astroid.AugAssign)
def eval_aug_assign(node: astroid.AugAssign, ctx: Context) -> None:
    """``x op= y`` as ``x = x op y``, for a bound target of an immutable sort.

    The target is resolved and checked before ``node.value`` is evaluated, in
    Python's own order, so a refused statement contributes no facts. Inside a
    for-loop over a trusted query the statement never reaches here with an
    outer target: ``_reject_loop_carried_state`` refuses the loop first, since
    the body is evaluated once and an accumulator would hold one iteration.
    """
    target = node.target
    if not isinstance(target, astroid.AssignName):
        raise UnsupportedError(
            "augmented assignment target must be a name, not",
            type(target).__name__,
        )
    current = ctx.scope.get(name=target.name)
    if current is None:
        raise UnsupportedError("cannot resolve name", target.name)
    if not isinstance(current, IMMUTABLE_SORTS):
        raise UnsupportedError(
            "augmented assignment is only supported for bool, int, float and "
            "str targets, which are rebound rather than mutated in place; got",
            current.type_name,
        )
    value = eval_expr(node=node.value, ctx=ctx)
    result = apply_bin_op(node.op.removesuffix("="), current, value, ctx=ctx)
    ctx.ownership.bind(target.name, result, ctx=ctx)
    ctx.scope.set(name=target.name, value=result)


@eval_stmt.register(astroid.Return)
def eval_return(node: astroid.Return, ctx: Context) -> None:
    value = eval_expr(node=node.value, ctx=ctx)
    ctx.ownership.share(value)
    ctx.returns.add(
        ReturnInfo(
            value=value,
            cond=ctx.interrupted.m_not(ctx=ctx),
        )
    )


@eval_stmt.register(astroid.If)
def eval_if_else(node: astroid.If, ctx: Context) -> None:
    assert node.test
    assert node.body

    test_ref = eval_expr(node=node.test, ctx=ctx)

    ctx_then = ctx.make_child()
    for subnode in node.body:
        eval_stmt(node=subnode, ctx=ctx_then)
    ctx_else = ctx.make_child()
    for subnode in node.orelse or []:
        eval_stmt(node=subnode, ctx=ctx_else)

    # update variables
    changed_vars = set(ctx_then.scope.layer) | set(ctx_else.scope.layer)
    for var_name in changed_vars:
        val_then = ctx_then.scope.get(name=var_name)
        val_else = ctx_else.scope.get(name=var_name)
        if val_then is None or val_else is None:
            continue
        value = if_expr(test_ref, val_then, val_else, ctx=ctx)
        ctx.scope.set(name=var_name, value=value)

    # The branch's assumptions and obligations apply only where it ran;
    # exceptional exits, returns, and trusted facts carry the same guard.
    guard = test_ref.m_bool(ctx=ctx)
    merge_branch_layers(branch=ctx_then, guard=guard, ctx=ctx)
    merge_branch_layers(branch=ctx_else, guard=guard.m_not(ctx=ctx), ctx=ctx)


@eval_stmt.register(astroid.Raise)
def eval_raise(node: astroid.Raise, ctx: Context) -> None:
    names: set[str] = set()
    for exc in (node.exc, node.cause):
        if exc is None:
            continue
        names.update(_get_all_bases(exc))
    ctx.exceptions.add(
        ExceptionInfo(
            name=next(_get_all_bases(node.exc)),
            names=names,
            cond=ctx.interrupted.m_not(ctx=ctx),
        )
    )


def _get_all_bases(node) -> typing.Iterator[str]:
    def_nodes = infer(node)
    for def_node in def_nodes:
        if isinstance(def_node, astroid.Instance):
            def_node = def_node._proxied
        if isinstance(node, astroid.Name):
            yield node.name

        if not isinstance(def_node, astroid.ClassDef):
            continue
        yield def_node.name
        for parent_node in def_node.bases:
            if isinstance(parent_node, astroid.Name):
                yield from _get_all_bases(parent_node)


@eval_stmt.register(astroid.Break)
def eval_break(node: astroid.Break, ctx: Context) -> None:
    # ``eval_for`` admits this only in a loop over a trusted query result,
    # and consumes the breaks of its own body. A break with no ``for`` around
    # it in its own function would otherwise be recorded on a layer nobody
    # reads (a helper's context is discarded at return), while at run time it
    # would leave whichever loop called the helper.
    if not break_has_own_loop(node):
        raise UnsupportedError(BREAK_OUTSIDE_LOOP)
    ctx.breaks.add(BreakInfo(cond=ctx.interrupted.m_not(ctx=ctx)))


BREAK_OUTSIDE_LOOP = "break outside a for-loop in the same function is not supported"


def break_has_own_loop(node: astroid.Break) -> bool:
    """Whether ``node`` sits in a ``for`` body within its own function."""
    return isinstance(_enclosing_loop(node), astroid.For)


@eval_stmt.register(astroid.Global)
@eval_stmt.register(astroid.ImportFrom)
@eval_stmt.register(astroid.Import)
@eval_stmt.register(astroid.Pass)
def eval_skip(node, ctx: Context) -> None:
    pass


@eval_stmt.register(astroid.For)
def eval_for(node: astroid.For, ctx: Context) -> None:
    from ._context._quantifier import Quantifier
    from ._proxies._row import QueryResultSort
    from ._proxies._list import TrustedStringListSort

    if node.orelse:
        raise UnsupportedError("for-else is not supported in v1")
    if not isinstance(node.target, astroid.AssignName):
        raise UnsupportedError(
            "tuple-unpack in for-loops is not supported in v1; "
            "trusted layers should return Row-shaped rows"
        )

    # ``continue`` and ``return`` stay refused anywhere in the body. ``break``
    # is admitted only in a loop over a trusted query result (see
    # ``_own_breaks`` and ``_constrain_stop``).
    def _walk_subnodes(nodes):
        for n in nodes:
            yield n
            for child in n.get_children():
                yield from _walk_subnodes([child])

    for sub in _walk_subnodes(node.body):
        if isinstance(sub, (astroid.Continue, astroid.Return)):
            raise UnsupportedError(
                f"{type(sub).__name__.lower()} inside a for-loop is not "
                f"supported in v1"
            )
    breaks = _own_breaks(node)
    refusal = static_break_refusal(node)
    if refusal is not None:
        raise UnsupportedError(refusal)

    literal_range_items = _literal_range_items(node.iter, ctx=ctx)
    if literal_range_items is None:
        literal_sequence_items = _literal_sequence_items(node.iter, ctx=ctx)
    else:
        literal_sequence_items = literal_range_items
    if literal_sequence_items is not None:
        if breaks:
            raise UnsupportedError(
                "break is supported only in a for-loop over a trusted query "
                "result, not over a literal sequence or range(N)"
            )
        _eval_unrolled_for(node=node, values=literal_sequence_items, ctx=ctx)
        return

    # Query results are the symbolic quantified case.
    # Literal lists/tuples and range(N) were handled above by concrete unrolling.
    iterable = eval_expr(node.iter, ctx=ctx)
    if not isinstance(iterable, (QueryResultSort, TrustedStringListSort)):
        raise UnsupportedError(
            f"for-loops can only iterate over trusted list[Row] or list[str] "
            f"returns, literal lists/tuples, or range(N) with a literal integer "
            f"in v1; got {type(iterable).__name__}"
        )
    if isinstance(iterable, TrustedStringListSort) and (
        iterable.iteration_origin is None
        or not iterable.expr.eq(iterable.iteration_origin)
    ):
        raise UnsupportedError(
            'symbolic iteration requires an unchanged trusted string-list return'
        )

    _reject_loop_carried_state(node, ctx=ctx)
    if breaks and list(ctx.quantifiers):
        # A helper whose loop breaks, called from a quantified loop body.
        raise UnsupportedError(
            "break inside a for-loop nested in a loop over a trusted query "
            "is not supported: the loop's stop index would depend on the "
            "enclosing iteration"
        )

    # Fresh symbolic index variable
    i_var = z3.FreshInt(f"loop_idx_{node.lineno}", ctx=ctx.z3_ctx)
    length = (
        iterable.length_expr if isinstance(iterable, QueryResultSort)
        else z3.Length(iterable.expr)
    )
    if breaks:
        stop = z3.FreshInt(f"loop_stop_{node.lineno}", ctx=ctx.z3_ctx)
        quantifier = Quantifier(
            bound_var=i_var,
            source=iterable,
            lower=z3.IntVal(0),
            upper=z3.If(stop < length, stop + 1, length),
            stop=stop,
            length=length,
        )
    else:
        quantifier = Quantifier(
            bound_var=i_var,
            source=iterable,
            lower=z3.IntVal(0),
            upper=length,
        )

    # The body gets its own scope layer, so a name it binds does not outlive
    # the loop. The quantified path runs the body once, for one symbolic row,
    # under a quantifier that is popped below: after the loop that value stands
    # for no particular iteration, and on the zero-row path the binding never
    # happened at all. Leaking it let ``for r in rows: addr = r.email`` followed
    # by ``send_email(addr, ...)`` prove, and Python leaks the loop variable the
    # same way. Dropping both is the fail-closed reading -- a later read raises
    # "cannot resolve name" from ``eval_name`` and skips the proof.
    body_ctx = ctx.make_child()

    # Bind loop variable to iterable.at(i)
    item_proxy = iterable.at(i_var, ctx=ctx)
    body_ctx.scope.set(name=node.target.name, value=item_proxy)

    # Push quantifier, evaluate body, pop quantifier
    body_ctx.quantifiers.add(quantifier)
    try:
        # The body scope is discarded. A shared trace guard follows methods
        # and item assignments through branches and detached helper frames,
        # whose writes would otherwise be lost too. Iterable evaluation and
        # independently unrolled loops remain outside this guard.
        with ctx.trace.guard(QUANTIFIED_LOOP_BODY):
            for stmt in node.body:
                eval_stmt(stmt, ctx=body_ctx)
    finally:
        body_ctx.quantifiers.layer.pop()

    bounds = quantifier.bounds_expr()
    if quantifier.stop is not None:
        # The loop also stops at the first iteration that ends the path early
        # (a refused trusted call, a failed precondition, a raise). Counting
        # that iteration as the stop keeps later iterations out of bounds: a
        # refusal before the ``break`` must not let the loop run on.
        broke = or_expr(
            *(brk.cond for brk in body_ctx.breaks.layer),
            *(exc.cond for exc in body_ctx.exceptions.layer),
            ctx=ctx,
        )
        _constrain_stop(quantifier, broke.expr, ctx=ctx)
        facts = [
            _mark_at_stop(fact, quantifier, broke.expr, ctx=ctx)
            for fact in body_ctx.facts.layer
        ]
    else:
        facts = list(body_ctx.facts.layer)
    for assumption in body_ctx.given.layer:
        ctx.given.add(types.bool(z3.ForAll(i_var, z3.Implies(bounds, assumption.expr))))
    for expected in body_ctx.expected.layer:
        wrapped = types.bool(z3.ForAll(i_var, z3.Implies(bounds, expected.expr)))
        proof_monitor.inherit(expected.expr, wrapped.expr)
        ctx.expected.add(wrapped)
    for fact in facts:
        ctx.facts.add(fact)
    for exc in body_ctx.exceptions.layer:
        reached = types.bool(z3.Exists(i_var, z3.And(bounds, exc.cond.expr)))
        # Symbolic loops must be exception-free even when an embedding caller
        # declares @deal.raises. We do not model which iteration aborts a loop.
        # A failed precondition is already an obligation of the body (quantified
        # above), and a trusted call's refusal is never one. Each iteration's
        # refusal is its own proposition, so an iteration that refuses drops its
        # own later facts and givens; a model may also let other iterations
        # refuse or not. One of those models is the real prefix (the later
        # iterations refuse at their first call), and an obligation must hold
        # in every model, so the extra ones cost only completeness, for sums of
        # either sign too. A completed run has no refusal at all.
        if exc.kind == RAISE:
            ctx.expected.add(reached.m_not(ctx=ctx))
        ctx.exceptions.add(exc._replace(cond=reached))


def _own_breaks(node: astroid.For) -> list[astroid.Break]:
    """The ``break`` statements that exit ``node`` itself.

    A break inside a nested loop exits that loop, so the walk does not descend
    into nested ``for``/``while`` bodies (their ``else`` is refused anyway).
    Nested ``def``/``lambda``/``class`` bodies cannot break an enclosing loop.
    """
    found: list[astroid.Break] = []
    pending = list(node.body)
    while pending:
        current = pending.pop()
        if isinstance(current, astroid.Break):
            found.append(current)
            continue
        if isinstance(
            current,
            (astroid.For, astroid.While, astroid.FunctionDef, astroid.Lambda,
             astroid.ClassDef),
        ):
            continue
        pending.extend(current.get_children())
    return found


def static_break_refusal(node: astroid.For) -> str | None:
    """Why ``node``'s own ``break`` is refused, decided from syntax alone.

    Shared with the runtime interpreter, which must refuse the same programs
    before running anything. ``eval_for`` also refuses a break in a loop it
    finds is nested in a quantified loop through a helper call, which only
    evaluation can see.
    """
    if not _own_breaks(node):
        return None
    if _enclosing_loop(node) is not None:
        return (
            "break inside a nested for-loop is not supported: the loop's stop "
            "index would depend on the enclosing iteration"
        )
    iterable = node.iter
    is_range = (
        isinstance(iterable, astroid.Call)
        and isinstance(iterable.func, astroid.Name)
        and iterable.func.name == "range"
    )
    if is_range or isinstance(iterable, (astroid.List, astroid.Tuple)):
        return (
            "break is supported only in a for-loop over a trusted query "
            "result, not over a literal sequence or range(N)"
        )
    return None


def _enclosing_loop(node: astroid.NodeNG) -> astroid.NodeNG | None:
    """The nearest loop around ``node`` in the same function, if any."""
    parent = node.parent
    while parent is not None and not isinstance(
        parent, (astroid.FunctionDef, astroid.Lambda, astroid.Module)
    ):
        if isinstance(parent, (astroid.For, astroid.While)):
            return parent
        parent = parent.parent
    return None


def _constrain_stop(quantifier, broke: z3.BoolRef, *, ctx: Context) -> None:
    """Pin ``quantifier.stop`` to the first iteration that breaks.

    ``broke`` is the body's break condition at the symbolic index. The loop
    runs iterations ``0..stop`` (``stop`` itself only up to the break), and
    ``stop == length`` when no iteration breaks. These three givens hold of
    every real run, so assuming them is sound. They are stated over the
    unconstrained index rather than nested inside the body's ``ForAll``:
    the facts read at ``j < stop`` are themselves only assumed within the
    reduced bounds, which is what makes the definition consistent.
    """
    i_var, stop, length = quantifier.bound_var, quantifier.stop, quantifier.length
    j = z3.FreshInt(f"loop_before_stop_{i_var}", ctx=ctx.z3_ctx)
    at = lambda index: z3.substitute(broke, (i_var, index))  # noqa: E731
    ctx.given.add(types.bool(z3.And(0 <= stop, stop <= length)))
    ctx.given.add(types.bool(
        z3.ForAll(j, z3.Implies(z3.And(0 <= j, j < stop), z3.Not(at(j))))
    ))
    ctx.given.add(types.bool(z3.Implies(stop < length, at(stop))))


#: How long ``_mark_at_stop`` may spend showing a fact sits on the break path,
#: further clamped to the proof's remaining CPU budget.
AT_STOP_CHECK_TIMEOUT_MS = 2_000


def _mark_at_stop(fact, quantifier, broke: z3.BoolRef, *, ctx: Context):
    """Mark a fact that happens only on the iteration that breaks.

    When the fact's condition implies the break condition at the same index,
    the fact can occur only at ``stop``: every earlier iteration does not
    break, so does not meet the condition. Aggregates then count it once, at
    ``stop``, exactly. The implication is checked without the proof's other
    assumptions, so it is a structural fact about the body. When it doesn't
    hold, the fact keeps the over-approximating per-iteration count. When the
    check is undecided, the proof is refused instead, so a timeout cannot
    surface as a counterexample.

    Only facts whose innermost loop is this one qualify: a fact in a loop
    nested inside the body still happens once per inner iteration.
    """
    if not fact.quantifiers or fact.quantifiers[-1] is not quantifier:
        return fact
    if len(fact.quantifiers) != 1:
        return fact
    solver = z3.Solver(ctx=ctx.z3_ctx)
    solver.set("timeout", proof_monitor.solver_timeout_ms(AT_STOP_CHECK_TIMEOUT_MS))
    solver.add(fact.cond.expr, z3.Not(broke))
    verdict = solver.check()
    if verdict == z3.unknown:
        raise UnsupportedError(
            f"could not decide whether {fact.name}() in a loop that can break "
            "happens only on the breaking iteration"
        )
    if verdict == z3.sat:
        return fact
    return fact._replace(at_stop=True)


def _reject_loop_carried_state(node: astroid.For, ctx: Context) -> None:
    """Refuse a quantified loop whose body carries state between iterations.

    The quantified path evaluates the body exactly once, for a single symbolic
    index, and every fact it emits is generalised over that index. A body that
    only reads the current row is faithful under that model. A body that
    *writes* a name it can see from a previous iteration is not: the write is
    modelled as happening once, so a counter is always ``1``, an accumulator
    holds one row's contribution rather than the sum, and a rebound outer name
    keeps its first-iteration value -- including on the zero-row path, where
    the loop body does not run at all.

    Modelling the accumulation properly means recurrences the quantified
    encoding has no vocabulary for, so v1 refuses instead, as
    ``docs/superpowers/specs/2026-05-25-symbolic-iteration-design.md``
    ("For-loop handler semantics") already specified and this handler did not
    enforce. See issue #123.

    The unrolled paths above are unaffected: concrete iteration re-evaluates
    the body per element, which models loop-carried state exactly.
    """
    assert isinstance(node.target, astroid.AssignName)
    if ctx.scope.get(node.target.name) is not None:
        raise UnsupportedError('symbolic loop target shadows an existing binding', node.target.name)
    for assigned in _body_bindings(node):
        if assigned.name == node.target.name:
            raise UnsupportedError(
                "reassigning the loop variable",
                repr(assigned.name),
                "inside a for-loop over a trusted query is not supported in "
                "v1: the body is evaluated once for a symbolic row, so the "
                "rebinding would be modelled as a single iteration",
            )
        if ctx.scope.get(assigned.name) is not None:
            raise UnsupportedError(
                "assigning to",
                repr(assigned.name),
                "-- a name bound outside the loop -- inside a for-loop over a "
                "trusted query is not supported in v1: the body is evaluated "
                "once for a symbolic row, so counters and accumulators would "
                "be modelled as a single iteration",
            )


def _body_bindings(node: astroid.For) -> typing.Iterator[astroid.AssignName]:
    """Every name the loop body binds in the scope that encloses the loop.

    Nested loops and branches count -- an accumulator one level in is still an
    accumulator. Comprehension targets and the bodies of nested ``def``/``class``
    statements do not: they bind in their own scope and cannot be read by the
    next iteration, which is what ``scope()`` distinguishes.
    """
    scope = node.scope()
    for stmt in node.body:
        for assigned in stmt.nodes_of_class(astroid.AssignName):
            if assigned.scope() is scope:
                yield assigned


def _literal_range_items(node: astroid.NodeNG, *, ctx: Context) -> list | None:
    if not isinstance(node, astroid.Call):
        return None
    if not isinstance(node.func, astroid.Name) or node.func.name != "range":
        return None
    inferred = infer(node.func)
    if not any(
        isinstance(defn, astroid.ClassDef) and defn.qname() == "builtins.range"
        for defn in inferred
    ):
        return None
    if node.keywords or len(node.args) != 1:
        raise UnsupportedError(
            "for-loops over range() only support range(N) with a literal "
            "integer in v1"
        )
    bound = node.args[0]
    if not isinstance(bound, astroid.Const) or not isinstance(bound.value, int):
        raise UnsupportedError(
            "for-loops over range() only support range(N) with a literal "
            "integer in v1"
        )
    return [types.int.val(i, ctx=ctx) for i in range(max(bound.value, 0))]


def _literal_sequence_items(node: astroid.NodeNG, *, ctx: Context) -> list | None:
    if not isinstance(node, (astroid.List, astroid.Tuple)):
        return None
    values = [eval_expr(item, ctx=ctx) for item in node.elts]
    # The implicit iterable retains every item, including repeated references
    # when the target reuses the original variable's name.
    for value in values:
        ctx.ownership.share(value)
    return values


def _eval_unrolled_for(
    *,
    node: astroid.For,
    values: list,
    ctx: Context,
) -> None:
    assert isinstance(node.target, astroid.AssignName)
    for value in values:
        ctx.ownership.bind(node.target.name, value, ctx=ctx)
        ctx.scope.set(name=node.target.name, value=value)
        for stmt in node.body:
            eval_stmt(stmt, ctx=ctx)
