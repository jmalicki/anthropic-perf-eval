"""Implied capacity rows for selected unit intervals in a cumulative."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


@dataclass
class WindowCover:
    """An augmented private model and the source and added indices for audit."""

    model: cp_model_pb2.CpModelProto
    report: dict


def _is_constant(expr) -> bool:
    return not expr.vars and not expr.coeffs


def _unit_start(model, index: int):
    row = model.constraints[index]
    if not row.HasField("interval"):
        raise ValueError(f"constraint {index} is not an interval")
    interval = row.interval
    start, end = interval.start, interval.end
    if (
        not _is_constant(interval.size)
        or interval.size.offset != 1
        or list(start.vars) != list(end.vars)
        or list(start.coeffs) != list(end.coeffs)
        or start.offset + 1 != end.offset
    ):
        raise ValueError(f"interval {index} must have constant size one and end structurally equal to start + 1")
    if len(row.enforcement_literal) > 1:
        raise ValueError(f"interval {index} has multiple presence literals")
    if not (_is_constant(start) or len(start.vars) == len(start.coeffs) == 1 and start.coeffs[0] != 0):
        raise ValueError(f"interval {index} requires a constant or single-variable affine start")
    return start, list(row.enforcement_literal)


def _domain_row(model, variable: int, bounds: list[int], literals: list[int]) -> None:
    row = model.constraints.add()
    row.enforcement_literal.extend(literals)
    row.linear.vars.append(variable)
    row.linear.coeffs.append(1)
    row.linear.domain.extend(bounds)


def _inside_literal(model, start, guards: list[int], lower: int, upper: int) -> int | bool:
    if _is_constant(start):
        return (guards[0] if guards else True) if lower <= start.offset <= upper else False

    var, coefficient = start.vars[0], start.coeffs[0]
    lo, hi = lower - start.offset, upper - start.offset
    if coefficient < 0:
        lo, hi, coefficient = -hi, -lo, -coefficient
    lo, hi = -(-lo // coefficient), hi // coefficient
    domain = model.variables[var].domain
    if lo > hi or all(b < lo or hi < a for a, b in zip(domain[::2], domain[1::2], strict=True)):
        return False
    if lo <= domain[0] and domain[-1] <= hi:
        return guards[0] if guards else True

    inside = len(model.variables)
    model.variables.add(domain=[0, 1])
    _domain_row(model, var, [max(lo, domain[0]), min(hi, domain[-1])], [inside])
    outside = []
    if domain[0] < lo:
        outside.extend((domain[0], lo - 1))
    if hi < domain[-1]:
        outside.extend((hi + 1, domain[-1]))
    _domain_row(model, var, outside, [*guards, -inside - 1])
    if guards:
        model.constraints.add().bool_or.literals.extend((-inside - 1, guards[0]))
    return inside


def add_unit_window_cover(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    cumulative: int,
    intervals: Iterable[int],
    window: tuple[int, int],
) -> WindowCover:
    """Append an implied cover for a selected subset whose count exceeds the window capacity.

    The original unguarded cumulative must have nonnegative constant capacity.
    Each selected member must have demand one and a unit interval with a constant
    or single-variable affine start. A member contributes exactly when present
    and starting in the half-open integer window. The source is preserved.
    """
    from ortools.sat import cp_model_pb2

    lower, stop = window
    if type(lower) is not int or type(stop) is not int or not -(2**63) <= lower < stop < 2**63:
        raise ValueError("window must be a nonempty half-open interval of signed 64-bit integers")
    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    if type(cumulative) is not int or not 0 <= cumulative < len(model.constraints):
        raise ValueError("cumulative must be an original constraint index")
    row = model.constraints[cumulative]
    if not row.HasField("cumulative") or row.enforcement_literal:
        raise ValueError("cover requires an unguarded cumulative constraint")
    resource = row.cumulative
    if not _is_constant(resource.capacity) or resource.capacity.offset < 0:
        raise ValueError("cover requires nonnegative constant cumulative capacity")
    capacity = resource.capacity.offset
    slots = capacity * (stop - lower)
    intervals = tuple(intervals)
    if not intervals or any(type(i) is not int or not 0 <= i < len(model.constraints) for i in intervals):
        raise ValueError("intervals must be original constraint indices")
    selected = set(intervals)
    if len(selected) != len(intervals):
        raise ValueError("interval indices must be distinct")
    if len(selected) <= slots:
        raise ValueError("selected interval count must exceed the window capacity")
    members = set()
    for index, demand in zip(resource.intervals, resource.demands, strict=True):
        if index in selected:
            if index in members or not _is_constant(demand) or demand.offset != 1:
                raise ValueError(f"interval {index} must occur exactly once with constant demand one")
            members.add(index)
    if missing := selected - members:
        raise ValueError(f"intervals are absent from cumulative {cumulative}: {sorted(missing)}")

    starts = {index: _unit_start(model, index) for index in sorted(members)}
    load_model(model)
    original_variables, original_constraints = len(model.variables), len(model.constraints)
    # Protobuf row references above remain valid while rows are appended.
    literals = {
        index: _inside_literal(model, start, guards, lower, stop - 1)
        for index, (start, guards) in starts.items()
    }
    coefficients = Counter()
    constant = 0
    for literal in literals.values():
        if type(literal) is bool:
            constant += literal
        elif literal >= 0:
            coefficients[literal] += 1
        else:
            coefficients[-literal - 1] -= 1
            constant += 1
    cover_index = len(model.constraints)
    cover = model.constraints.add(name=f"unit_window_cover_{cumulative}_{cover_index}").linear
    for var, coefficient in sorted(coefficients.items()):
        if coefficient:
            cover.vars.append(var)
            cover.coeffs.append(coefficient)
    cover.domain.extend((-(2**63), slots - constant))
    load_model(model)
    report = {
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "source_cumulative_index": cumulative,
        "source_cumulative_name": row.name,
        "window": [lower, stop],
        "capacity_per_time": capacity,
        "window_capacity": slots,
        "cover_constraint_index": cover_index,
        "new_variables": len(model.variables) - original_variables,
        "new_constraints": len(model.constraints) - original_constraints,
        "contributions": literals,
    }
    return WindowCover(model, report)
