"""Python value-domain constraints for externally supplied symbolic values."""

from __future__ import annotations

import typing

import z3

from ._proxies import BoolSort, DictSort, SetSort, StrSort, VarTupleSort
from ._proxies._row import QueryResultSort, RowSort, z3_datatype_for_row
from ._strings import string_domain

if typing.TYPE_CHECKING:
    from ._context import Context
    from ._proxies import ProxySort


def add_value_domain(value: ProxySort, *, ctx: Context) -> None:
    """Constrain a newly materialized value to Python's represented domain."""
    from ._context import LazyDomain

    condition = value_domain(value)
    if not z3.is_true(condition):
        domain = BoolSort(condition)
        ctx.given.add(domain)
        if isinstance(value, (StrSort, RowSort, QueryResultSort)):
            ctx.lazy_domains.add(LazyDomain(term=domain, value=value))
        # Only free input symbols have an independent domain witness. A
        # domain on a derived expression can itself be contradictory.
        if z3.is_const(value.expr) and value.expr.decl().kind() == z3.Z3_OP_UNINTERPRETED:
            ctx.pure_domains.add(domain)


def value_domain(value: ProxySort) -> z3.BoolRef:
    """Include Unicode invariants recursively, only for actual container items.

    Array encodings also contain absent dictionary entries and nonmembers of
    sets. Those values are not Python data and must not restrict the domain.
    """
    expr = value.expr
    if isinstance(value, StrSort):
        return string_domain(expr)
    if isinstance(value, QueryResultSort):
        index = z3.FreshInt('unicode_row', ctx=expr.ctx)
        domain = _row_domain(value.array_expr[index], value.row_schema)
        if z3.is_true(domain):
            return domain
        present = z3.And(index >= 0, index < value.length_expr)
        return z3.ForAll(index, z3.Implies(present, domain))
    if isinstance(value, RowSort):
        return _row_domain(expr, value.schema)
    if isinstance(value, VarTupleSort) and value.subtypes:
        index = z3.FreshInt('unicode_item', ctx=expr.ctx)
        domain = value_domain(value.subtypes[0].wrap(expr[index]))
        if z3.is_true(domain):
            return domain
        present = z3.And(index >= 0, index < z3.Length(expr))
        return z3.ForAll(index, z3.Implies(present, domain))
    if isinstance(value, DictSort) and value.subtypes:
        key = z3.FreshConst(expr.domain(), prefix='unicode_key')
        item = z3.Select(expr, key)
        key_domain = value_domain(value.subtypes[0].wrap(key))
        item_domain = value_domain(value.subtypes[1].wrap(value.item_sort.value(item)))
        domains = [term for term in (key_domain, item_domain) if not z3.is_true(term)]
        if not domains:
            return z3.BoolVal(True, ctx=expr.ctx)
        return z3.ForAll(
            key, z3.Implies(value.item_sort.exists(item), z3.And(*domains)),
        )
    if isinstance(value, SetSort) and value.subtypes:
        item = z3.FreshConst(expr.domain(), prefix='unicode_member')
        domain = value_domain(value.subtypes[0].wrap(item))
        if z3.is_true(domain):
            return domain
        return z3.ForAll(item, z3.Implies(z3.IsMember(item, expr), domain))
    return z3.BoolVal(True, ctx=expr.ctx)


def _row_domain(expr: z3.ExprRef, schema: type) -> z3.BoolRef:
    """The Unicode domain of every ``str`` field, under one quantifier.

    One ``string_domain`` per field would give the solver one quantifier per
    field; a row with several text fields then costs several times as much to
    refute. Sharing the bound index is equivalent: each field's conjunct is
    guarded by that field's own length.
    """
    datatype = z3_datatype_for_row(schema)
    fields = [
        datatype.accessor(0, index)(expr)
        for index, field_type in enumerate(schema.__annotations__.values())
        if field_type is str
    ]
    if not fields:
        return z3.BoolVal(True, ctx=expr.ctx)
    if len(fields) == 1:
        return string_domain(fields[0])
    index = z3.FreshInt('string_index', ctx=expr.ctx)
    return z3.ForAll(index, z3.And(*(_code_point_at(field, index) for field in fields)))


def _code_point_at(text: z3.SeqRef, index: z3.ArithRef) -> z3.BoolRef:
    """``text[index]`` is a Unicode code point whenever ``index`` is in range."""
    return z3.Implies(
        z3.And(index >= 0, index < z3.Length(text)),
        z3.ULE(text[index], z3.BitVecVal(0x10FFFF, 21, ctx=text.ctx)),
    )


#: A model's query result longer than this is not decoded row by row; the
#: theorem then checks the domain with the solver instead.
MAX_LAZY_ROWS = 1_000

#: The largest Unicode code point; ``string_domain`` bounds every element by it.
MAX_CODE_POINT = 0x10FFFF


def lazy_domain_holds(value: ProxySort, model: z3.ModelRef) -> bool:
    """Whether ``value_domain(value)`` is true in ``model``, decided by decoding.

    Only a ``True`` answer is relied on: it means every string the domain
    bounds has, in the model, a concrete value whose code points are all at
    most U+10FFFF, which is exactly what the domain's quantifier states. Any
    value the model does not make concrete, or a query result too long to
    decode, answers ``False`` and the caller falls back to the solver.

    >>> from clauz3._vendor.deal_solver._strings import string_sort
    >>> s = z3.Const('s', string_sort())
    >>> solver = z3.Solver()
    >>> solver.add(s == z3.Unit(z3.BitVecVal(0x41, 21)))
    >>> solver.check() == z3.sat and lazy_domain_holds(StrSort(s), solver.model())
    True
    >>> solver = z3.Solver()
    >>> solver.add(s == z3.Unit(z3.BitVecVal(0x110000, 21)))
    >>> solver.check() == z3.sat and lazy_domain_holds(StrSort(s), solver.model())
    False
    """
    texts = _bounded_strings(value, model)
    if texts is None:
        return False
    return all(
        _code_points_valid(model.eval(text, model_completion=True)) for text in texts
    )


def _bounded_strings(value: ProxySort, model: z3.ModelRef) -> list[z3.SeqRef] | None:
    """The string terms ``value_domain(value)`` bounds, or None if undecidable."""
    if isinstance(value, StrSort):
        return [value.expr]
    if isinstance(value, RowSort):
        return _row_strings(value.expr, value.schema)
    if isinstance(value, QueryResultSort):
        length = model.eval(value.length_expr, model_completion=True)
        if not z3.is_int_value(length) or length.as_long() > MAX_LAZY_ROWS:
            return None
        return [
            text
            for index in range(length.as_long())
            for text in _row_strings(value.array_expr[index], value.row_schema)
        ]
    return None


def _row_strings(expr: z3.ExprRef, schema: type) -> list[z3.SeqRef]:
    datatype = z3_datatype_for_row(schema)
    return [
        datatype.accessor(0, index)(expr)
        for index, field_type in enumerate(schema.__annotations__.values())
        if field_type is str
    ]


def _code_points_valid(text: z3.ExprRef) -> bool:
    """Whether a concrete sequence's elements are all Unicode code points."""
    pending = [z3.simplify(text)]
    while pending:
        node = pending.pop()
        if z3.is_app_of(node, z3.Z3_OP_SEQ_EMPTY):
            continue
        if z3.is_app_of(node, z3.Z3_OP_SEQ_CONCAT):
            pending.extend(node.children())
            continue
        if not z3.is_app_of(node, z3.Z3_OP_SEQ_UNIT):
            return False
        point = node.arg(0)
        if not z3.is_bv_value(point) or point.as_long() > MAX_CODE_POINT:
            return False
    return True
