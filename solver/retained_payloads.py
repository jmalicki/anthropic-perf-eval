"""Allocate immutable store payloads across one or more later users in a fixed calendar."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Payload:
    start: int
    width: int


def span(first, last):
    if first < 0 or first > last:
        raise ValueError("invalid inclusive lifetime")
    return (1 << (last + 1)) - (1 << first)


def allocate(payloads, reads, busy, *, mode, budget):
    """Choose which reads of a common tuple can use retained scratch.

    Each retained payload is one contiguous allocation through the last
    selected read. The caller's occupied bitsets include interfering scratch
    writes and live versions. All payloads coexist at the first eligible
    read. A read is (calendar point, saved cost); all payloads are required.
    """
    from ortools.sat.python import cp_model

    if mode not in ("reload", "retain", "open") or not isfinite(budget) or budget <= 0:
        raise ValueError("expected a storage mode and a positive deterministic budget")
    if not payloads or not reads or any(type(b) is not int or b < 0 for b in busy):
        raise ValueError("invalid resource calendar")
    if any(p.width <= 0 or not 0 <= p.start < min(t for t, _ in reads) for p in payloads):
        raise ValueError("expected payload definitions before every read")
    if any(type(c) is not int or c <= 0 for _, c in reads):
        raise ValueError("read costs must be positive integers")
    model = cp_model.CpModel()
    keep = [model.new_bool_var(f"keep_{i}") for i in range(len(reads))]
    active = model.new_bool_var("some_retention")
    model.add_max_equality(active, keep)
    for v in keep:
        if mode != "open":
            model.add(v == int(mode == "retain"))
    intervals = []
    bases = []
    for index, payload in enumerate(payloads):
        # If even one bank is too large, reloading is still a valid alternative.
        limit = len(busy) - payload.width
        base = model.new_int_var(0, max(0, limit), f"base_{index}")
        bases.append(base)
        intervals.append(model.new_optional_fixed_size_interval_var(base, payload.width, active, f"bank_{index}"))
        for (point, _), guard in zip(reads, keep, strict=True):
            lifetime = span(payload.start, point)
            eligible = [i for i in range(limit + 1) if not any(mask & lifetime for mask in busy[i : i + payload.width])]
            if eligible:
                model.add_linear_expression_in_domain(base, cp_model.Domain.from_values(eligible)).only_enforce_if(
                    guard
                )
            else:
                model.add(guard == 0)
    model.add_no_overlap(intervals)
    model.minimize(sum(cost * (1 - guard) for (_, cost), guard in zip(reads, keep, strict=True)))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.solution_info())
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    return {
        "status": solver.status_name(status),
        "cost": round(solver.objective_value) if feasible else None,
        "bound": solver.best_objective_bound if feasible else None,
        "bases": [solver.value(b) for b in bases] if feasible and solver.value(active) else [],
        "keep": [solver.boolean_value(g) for g in keep] if feasible else None,
        "deterministic": solver.response_proto.deterministic_time,
    }
