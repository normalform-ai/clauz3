"""Quantifier frame for symbolic for-loops over trusted query returns."""
from __future__ import annotations

import typing
from dataclasses import dataclass

import z3

if typing.TYPE_CHECKING:
    from .._proxies._list import TrustedStringListSort
    from .._proxies._row import QueryResultSort


@dataclass(frozen=True)
class Quantifier:
    """One for-loop frame's binding."""

    bound_var: z3.ArithRef
    source: "QueryResultSort | TrustedStringListSort"
    lower: z3.ArithRef
    upper: z3.ArithRef
    # A loop whose body can ``break`` runs only up to its first breaking
    # iteration. ``stop`` names that index (``length`` when no iteration
    # breaks), and ``upper`` is then ``If(stop < length, stop + 1, length)``
    # rather than ``length``, so every consumer of ``upper`` sees exactly the
    # iterations that run. ``eval_for`` constrains ``stop`` after the body.
    stop: z3.ArithRef | None = None
    length: z3.ArithRef | None = None

    def bounds_expr(self) -> z3.BoolRef:
        return z3.And(self.lower <= self.bound_var, self.bound_var < self.upper)
