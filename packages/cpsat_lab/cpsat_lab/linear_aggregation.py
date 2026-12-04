"""Derive implied integer inequalities from weighted sides of original linear rows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from math import gcd
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ._model import load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

_MIN, _MAX = -(1 << 63), (1 << 63) - 1


@dataclass(frozen=True)
class LinearRowSide:
    """An original constraint index, its finite side, and a nonnegative integer weight."""

    row: int
    side: Literal["lower", "upper"]
    weight: int = 1


@dataclass
class LinearAggregation:
    """A private augmented protobuf and the exact arithmetic receipt."""

    model: cp_model_pb2.CpModelProto
    report: dict


def add_linear_aggregation(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    sides: Iterable[LinearRowSide],
) -> LinearAggregation:
    """Append the rounded sum of caller-selected finite sides of original linear rows.

    Orient each side as a lower bound, sum with nonnegative integer weights,
    then divide by the GCD of the surviving coefficients and round the bound up.
    The appended row holds under the conjunction of the positive-weight guards.
    """
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)

    coefficients = Counter()
    guards = set()
    lower = 0
    premises = []
    for item in sides:
        if not isinstance(item, LinearRowSide):
            raise TypeError("sides must contain LinearRowSide entries")
        if type(item.row) is not int or not 0 <= item.row < len(model.constraints):
            raise ValueError("row must be an original constraint index")
        if item.side not in ("lower", "upper"):
            raise ValueError("side must be 'lower' or 'upper'")
        if type(item.weight) is not int or item.weight < 0:
            raise ValueError("weight must be a nonnegative integer")
        if not item.weight:
            continue
        row = model.constraints[item.row]
        if not row.HasField("linear") or not row.linear.domain:
            raise ValueError(f"row {item.row} must be linear with a nonempty domain")
        sign = 1 if item.side == "lower" else -1
        bound = row.linear.domain[0 if sign == 1 else -1]
        if not _MIN < bound < _MAX:
            raise ValueError(f"row {item.row} has no supported finite {item.side} bound")
        factor = sign * item.weight
        for index, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True):
            if index >= 0:
                coefficients[index] += factor * coefficient
            else:
                coefficients[~index] -= factor * coefficient
        lower += factor * bound
        guards.update(row.enforcement_literal)
        premises.append(
            {
                "row": item.row,
                "side": item.side,
                "weight": item.weight,
                "bound": bound,
                "guards": list(row.enforcement_literal),
            }
        )

    if not premises:
        raise ValueError("at least one positive-weight side is required")
    if any(~guard in guards for guard in guards):
        raise ValueError("selected sides have contradictory enforcement literals")

    terms = [(i, coeff) for i, coeff in sorted(coefficients.items()) if coeff]
    divisor = gcd(*(coeff for _, coeff in terms)) or 1
    rounded = -(-lower // divisor)
    derived = [(i, coeff // divisor) for i, coeff in terms]
    if not _MIN < rounded < _MAX or any(abs(coeff) > _MAX for _, coeff in derived):
        raise ValueError("rounded aggregation exceeds the supported signed 64-bit range")

    index = len(model.constraints)
    ordered_guards = sorted(guards)
    row = model.constraints.add(name=f"implied_linear_aggregation_{index}", enforcement_literal=ordered_guards).linear
    row.vars.extend(i for i, _ in derived)
    row.coeffs.extend(coeff for _, coeff in derived)
    row.domain.extend([rounded, _MAX])
    load_model(model)

    return LinearAggregation(
        model,
        {
            "source_sha256": sha256(data).hexdigest(),
            "premises": premises,
            "guards": ordered_guards,
            "weighted_sum": {"terms": [list(term) for term in terms], "lower_bound": lower},
            "divisor": divisor,
            "derived": {"terms": [list(term) for term in derived], "lower_bound": rounded, "constraint_index": index},
        },
    )
