from __future__ import annotations

import typing

import z3

from ._exceptions import UnsupportedError
from ._strings import is_string_expr, string_value


def _store(items, k, v):
    if isinstance(items, set):
        items.add(k)
    else:
        items[k] = v
    return items


GLOBALS = dict(
    Unit=lambda x: [x],
    Seq=lambda _: [],
    Empty=lambda x: x,
    Concat=lambda x, y: x + y,
    K=lambda x, y: set() if y is False else dict(),
    Store=_store,
    new=lambda _, val: val,

    # types
    Int=int,
    Real=float,
    FPSort=lambda x, y: float,
)


def _decode(value: z3.ExprRef) -> object:
    """Decode structure before the legacy primitive-display fallback.

    A sequence of strings and a string are different sorts even though both
    display with Unit/Concat. Inspecting the AST preserves that distinction
    without evaluating datatype constructor names or adding eval bindings.
    """
    if is_string_expr(value):
        try:
            return string_value(value)
        except UnsupportedError:
            return str(value)
    if z3.is_app_of(value, z3.Z3_OP_SEQ_EMPTY):
        return []
    if z3.is_app_of(value, z3.Z3_OP_SEQ_UNIT):
        return [_decode(value.arg(0))]
    if z3.is_app_of(value, z3.Z3_OP_SEQ_CONCAT):
        parts = [_decode(child) for child in value.children()]
        if all(isinstance(part, list) for part in parts):
            return [item for part in parts for item in part]
        return str(value)
    if z3.is_app_of(value, z3.Z3_OP_CONST_ARRAY):
        return set() if z3.is_false(value.arg(0)) else {}
    if z3.is_app_of(value, z3.Z3_OP_STORE):
        items = _decode(value.arg(0))
        key = _decode(value.arg(1))
        item = _decode(value.arg(2))
        if isinstance(items, (set, dict)):
            try:
                return _store(items, key, item)
            except TypeError:
                # A model outside the Python container domain should remain
                # printable, including an unhashable symbolic key.
                pass
        return str(value)
    if z3.is_app_of(value, z3.Z3_OP_DT_CONSTRUCTOR):
        name = str(value.decl().name())
        if name == 'new' and value.num_args() == 2:
            # The dictionary model wraps each payload in (exists, value).
            return _decode(value.arg(1))
        if value.num_args():
            fields = ', '.join(repr(_decode(child)) for child in value.children())
            return f'{name}({fields})'
        return str(value)
    try:
        return eval(repr(value), GLOBALS)
    except (NameError, SyntaxError):
        return str(value)


#: The most rows of one query result a counterexample lists.
MAX_ROWS_SHOWN = 10


class _MoreRows:
    """Marks a truncated row list; shown as ``...``."""

    def __repr__(self) -> str:
        return '...'


MORE_ROWS = _MoreRows()


class RowView:
    """A query row in a counterexample, shown as ``Court(name='a', cost=31)``."""

    def __init__(self, sort_name: str, fields: dict[str, object]) -> None:
        self.sort_name = sort_name
        self.fields = fields

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, RowView)
            and (self.sort_name, self.fields) == (other.sort_name, other.fields)
        )

    def __repr__(self) -> str:
        fields = ', '.join(f'{k}={v!r}' for k, v in self.fields.items())
        return f'{self.sort_name}({fields})'


def _row_view(value: z3.ExprRef) -> object:
    """Show a datatype row with its field names; anything else as decoded."""
    if not z3.is_app_of(value, z3.Z3_OP_DT_CONSTRUCTOR):
        return _decode(value)
    sort = value.sort()
    constructor = value.decl()
    index = next(
        i for i in range(sort.num_constructors())
        if sort.constructor(i).eq(constructor)
    )
    names = [sort.accessor(index, j).name() for j in range(constructor.arity())]
    # Row sorts are named ``module.Class#serial`` (``_row._sort_name``).
    sort_name = sort.name().rsplit('#', 1)[0].rsplit('.', 1)[-1]
    return RowView(sort_name, {
        name: _decode(child) for name, child in zip(names, value.children())
    })


def query_lengths(model: z3.ModelRef) -> list[z3.ArithRef]:
    """The ``<result>_len`` constants of the query results in ``model``."""
    decls = {decl.name(): decl for decl in model.decls()}
    return [
        decls[name + '_len']() for name, decl in decls.items()
        if _is_query_result(decl, decls.get(name + '_len'))
    ]


def _is_query_result(
    array: z3.FuncDeclRef | None, length: z3.FuncDeclRef | None,
) -> bool:
    """Whether ``array``/``length`` are a trusted ``list[Row]`` return.

    Matches the encoding in ``_func._materialize_query_result``: an Int-indexed
    array of a Row datatype (sort ``module.Class#serial``, see
    ``_row._sort_name``) beside an Int ``<name>_len``. A user's
    ``dict[int, int]`` argument next to an ``int`` named ``<name>_len`` is not
    one, so it keeps the generic rendering.
    """
    if array is None or length is None or array.arity() or length.arity():
        return False
    const = array()
    if not (z3.is_array(const) and const.domain() == z3.IntSort(const.ctx)):
        return False
    row_sort = const.range()
    return (
        isinstance(row_sort, z3.DatatypeSortRef)
        and '#' in row_sort.name()
        and length.range() == z3.IntSort(const.ctx)
    )


class Model:
    _model: z3.ModelRef

    def __init__(self, model: z3.ModelRef) -> None:
        self._model = model

    def __iter__(self) -> typing.Iterator[tuple[str, object]]:
        decls = {decl.name(): decl for decl in self._model.decls()}
        for name, decl in decls.items():
            if '!' in name:
                # Fresh solver-internal symbols (loop indices, stop indices,
                # aggregate witnesses): no reader can map them to the program.
                continue
            z3_val = self._model[decl]
            if isinstance(z3_val, z3.FuncInterp):  # pragma: no cover
                continue
            if name.endswith('_len') and _is_query_result(
                decls.get(name[:-4]), decl,
            ):
                continue  # shown as the result's row count
            rows = self._query_rows(name, decls)
            yield name, _decode(z3_val) if rows is None else rows

    def _query_rows(
        self, name: str, decls: dict[str, z3.FuncDeclRef],
    ) -> list[object] | None:
        """A query result's rows ``[0, len)``, when ``name`` is one.

        Trusted list[Row] returns are an Int-indexed array ``name`` beside an
        Int ``name_len``. The array's model is often a constant (``K``) or a
        lambda, which the generic decoder can't list, so read each row.
        """
        array, length = decls.get(name), decls.get(name + '_len')
        if not _is_query_result(array, length):
            return None
        assert array is not None and length is not None
        const = array()
        count = self._model.eval(length(), model_completion=True)
        if not z3.is_int_value(count):
            return None
        shown: list[object] = [
            _row_view(self._model.eval(z3.Select(const, i), model_completion=True))
            for i in range(min(count.as_long(), MAX_ROWS_SHOWN))
        ]
        if count.as_long() > MAX_ROWS_SHOWN:
            shown.append(MORE_ROWS)
        return shown

    def __bool__(self) -> bool:
        # What is shown, not what the solver assigned: a model of only hidden
        # solver symbols would otherwise print as ``Example: .``.
        return any(True for _ in self)

    def __str__(self) -> str:
        return ', '.join(f'{k}={v!r}' for k, v in sorted(self))

    def __repr__(self) -> str:
        return f'{type(self).__name__}({repr(self._model)})'
