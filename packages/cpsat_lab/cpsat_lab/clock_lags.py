"""Project source linear constraints onto pairs of caller-designated clocks."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


@dataclass(frozen=True)
class ClockLag:
    """Under all signed guards, after >= before + minimum_delay (original proto indices)."""

    source_row: int
    before: int
    after: int
    minimum_delay: int
    guards: tuple[int, ...]


def project_bounded_lags(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto, *, clocks: Iterable[int]
) -> list[ClockLag]:
    """Derive clock differences from rows with a bounded residual expression.

    Select the two clock terms by original variable index. Their coefficients
    must be +1 and -1 after combining repeated terms. Original row guards
    carry through. If one unfixed residual Boolean remains, also return the
    stronger consequence for each polarity that improves a bound.
    """
    from ortools.sat import cp_model_pb2

    model = cp_model_pb2.CpModelProto.FromString(snapshot(source))
    load_model(model)
    selected = set()
    for index in clocks:
        if type(index) is not int or not 0 <= index < len(model.variables):
            raise ValueError("clocks must be original variable indices")
        selected.add(index)
    result = []
    for index, row in enumerate(model.constraints):
        if not row.HasField("linear") or len(row.linear.vars) < 3 or not row.linear.domain:
            continue
        coefficients = Counter()
        for var, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True):
            coefficients[var] += coefficient
        terms = {var: coeff for var, coeff in coefficients.items() if coeff}
        pair = sorted((terms[var], var) for var in terms.keys() & selected)
        if len(pair) != 2 or pair[0][0] != -1 or pair[1][0] != 1 or len(terms) == 2:
            continue
        before, after = pair[0][1], pair[1][1]
        guards = tuple(dict.fromkeys(row.enforcement_literal))
        fixed = {lit if lit >= 0 else ~lit: int(lit >= 0) for lit in guards}
        if len(fixed) != len(guards):
            continue  # The original guards contradict one another.
        minimum = maximum = 0
        free = []
        for var in terms.keys() - selected:
            coeff = terms[var]
            domain = model.variables[var].domain
            lo, hi = domain[0], domain[-1]
            if var in fixed:
                lo = hi = fixed[var]
            minimum += min(coeff * lo, coeff * hi)
            maximum += max(coeff * lo, coeff * hi)
            if lo < hi:
                free.append((var, coeff, lo, hi))
        lower, upper = row.linear.domain[0], row.linear.domain[-1]
        has_lower, has_upper = lower != -(1 << 63), upper != (1 << 63) - 1
        if has_lower:
            result.append(ClockLag(index, before, after, lower - maximum, guards))
        if has_upper:
            result.append(ClockLag(index, after, before, minimum - upper, guards))
        if len(free) == 1 and free[0][2:] == (0, 1):
            var, coeff, _, _ = free[0]
            # At the smaller residual, the lower clock bound gains its full span.
            span = abs(coeff)
            if has_lower:
                lit = ~var if coeff > 0 else var
                result.append(ClockLag(index, before, after, lower - maximum + span, (*guards, lit)))
            if has_upper:
                lit = var if coeff > 0 else ~var
                result.append(ClockLag(index, after, before, minimum - upper + span, (*guards, lit)))
    return result
