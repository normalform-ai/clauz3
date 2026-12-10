from __future__ import annotations

import typing

import z3

from .._ownership import Ownership
from ._layer import BreakInfo, ExceptionInfo, FactInfo, LazyDomain, Layer, ReturnInfo
from ._quantifier import Quantifier
from ._scope import Scope
from ._trace import Trace


if typing.TYPE_CHECKING:
    from .._proxies import BoolSort, ProxySort


class Context(typing.NamedTuple):
    # z3 context which should be used everywhere where z3 asks to use it.
    # Since z3 freaks out when we provide an explicit context
    # (supposedly, because we forget to pass it in some places),
    # this value is always None at the moment.
    z3_ctx: z3.Context | None

    # Scope holds z3 values for all variables executed up to the current line.
    scope: Scope
    ownership: Ownership
    frame: object

    # Given are checks that we don't validate but assume them to be always true.
    # For example, post-conditions of all functions the current function calls.
    given: Layer[BoolSort]

    # Generated domains on free input symbols are jointly satisfiable when
    # there are no other assumptions. Keep provenance for that fast path.
    pure_domains: Layer[BoolSort]

    # Unicode domains whose truth in a model can be checked by decoding the
    # model's strings (see ``_domains.lazy_domain_holds``). The theorem
    # solves without them first and keeps a model only after that check.
    lazy_domains: Layer[LazyDomain]

    # Expected are checks we do validate. For example, all `assert` statements.
    expected: Layer[BoolSort]

    exceptions: Layer[ExceptionInfo]    # all raised exceptions
    returns: Layer[ReturnInfo]          # all returned values
    breaks: Layer[BreakInfo]            # breaks of the innermost loop body
    facts: Layer[FactInfo]              # trusted function invocations
    quantifiers: Layer[Quantifier]      # for-loop quantifier frames

    # Trace is a collection of all function names in the current call stack.
    # It is used to mock recursive calls.
    trace: Trace

    # exceptions occured during evaluation
    skips: list[Exception]

    # the user-provided function to extract contracts from called functions
    get_contracts: typing.Callable[[typing.Any], typing.Iterator]
    get_guarantees: typing.Callable[[typing.Any], typing.Iterator]

    @classmethod
    def make_empty(cls, *, get_contracts, get_guarantees=None, **kwargs) -> Context:
        if get_guarantees is None:
            get_guarantees = _empty_guarantees
        obj = cls(
            z3_ctx=None,
            scope=Scope.make_empty(),
            ownership=Ownership(),
            frame=object(),
            given=Layer(),
            pure_domains=Layer(),
            lazy_domains=Layer(),
            expected=Layer(),
            exceptions=Layer(),
            returns=Layer(),
            breaks=Layer(),
            facts=Layer(),
            quantifiers=Layer(),
            trace=Trace(),
            skips=[],
            get_contracts=get_contracts,
            get_guarantees=get_guarantees,
        )
        return obj.evolve(**kwargs)

    @property
    def interrupted(self) -> BoolSort:
        from .._proxies import or_expr
        return or_expr(
            *[exc.cond.m_bool(ctx=self) for exc in self.exceptions],
            *[ret.cond.m_bool(ctx=self) for ret in self.returns],
            *[brk.cond.m_bool(ctx=self) for brk in self.breaks],
            ctx=self,
        )

    def add_exception(self, exc: type, msg: str = '', cond: BoolSort | None = None) -> None:
        if cond is None:
            from .._proxies import BoolSort
            cond = BoolSort.val(True, ctx=self)

        self.exceptions.add(ExceptionInfo(
            name=exc.__name__,
            names={base.__name__ for base in exc.mro()[:-1]},
            cond=cond,
            message=msg,
        ))

    @property
    def return_value(self) -> ProxySort | None:
        returns = list(self.returns)
        if not returns:
            return None
        result = returns[0]
        for other in returns[1:]:
            result = result.merge(other, ctx=self)
        return result.value

    @property
    def evolve(self) -> typing.Callable[..., Context]:
        return self._replace

    def make_child(self) -> Context:
        return self.evolve(
            scope=self.scope.make_child(),
            given=self.given.make_child(),
            pure_domains=self.pure_domains.make_child(),
            lazy_domains=self.lazy_domains.make_child(),
            expected=self.expected.make_child(),
            exceptions=self.exceptions.make_child(),
            returns=self.returns.make_child(),
            breaks=self.breaks.make_child(),
            facts=self.facts.make_child(),
            quantifiers=self.quantifiers.make_child(),
        )


def _empty_guarantees(_func) -> typing.Iterator:
    return iter(())
