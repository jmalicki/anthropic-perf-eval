"""Recover compulsory unit-resource windows across alternative precedence paths."""

from collections import Counter, defaultdict
from hashlib import sha256

from ._model import load_model, snapshot
from .window_cover import _unit_start

_MIN, _MAX = -(1 << 63), (1 << 63) - 1


def _arcs(model):
    """Under each guard set, collect implications clock[v] >= clock[u] + lag."""
    by_guards = defaultdict(set)
    for row in model.constraints:
        guard = frozenset(row.enforcement_literal)
        if row.HasField("linear"):
            expr = row.linear
            if not expr.domain or len(expr.vars) != 2 or sorted(expr.coeffs) != [-1, 1]:
                continue
            u, v = expr.vars if expr.coeffs[0] == -1 else reversed(expr.vars)
            if expr.domain[0] != _MIN:
                by_guards[guard].add((u, v, expr.domain[0]))
            if expr.domain[-1] != _MAX:
                by_guards[guard].add((v, u, -expr.domain[-1]))
        elif row.HasField("lin_max"):
            target = row.lin_max.target
            if list(target.coeffs) != [1]:
                continue
            for expr in row.lin_max.exprs:
                if list(expr.coeffs) == [1]:
                    by_guards[guard].add((expr.vars[0], target.vars[0], expr.offset - target.offset))
    return by_guards


def _dates(model, end, arcs, starts):
    # Forward distances bound clock; backward distances bound end - clock.
    # A finite pass limit suffices for soundness even in an infeasible branch.
    release = [v.domain[0] for v in model.variables]
    tail = [release[end] - v.domain[-1] for v in model.variables]
    tail[end] = 0
    edges = sorted(arcs)
    upper = [v.domain[-1] for v in model.variables]
    tail_upper = [upper[end] - v.domain[0] for v in model.variables]
    for values, ceilings, steps in (
        (release, upper, edges),
        (tail, tail_upper, [(v, u, d) for u, v, d in reversed(edges)]),
    ):
        for _ in range(len(values)):
            changed = False
            for u, v, delay in steps:
                bound = values[u] + delay
                if bound > ceilings[v]:
                    return None
                if bound > values[v]:
                    values[v] = bound
                    changed = True
            if not changed:
                break
    return [(release[c], tail[c]) for c in starts]


def _unit_jobs(model, resource):
    row = model.constraints[resource]
    if not row.HasField("cumulative") or row.enforcement_literal:
        raise ValueError("resource must be an unconditional cumulative")
    cumulative = row.cumulative
    capacity = cumulative.capacity
    if capacity.vars or capacity.offset <= 0:
        raise ValueError("resource needs a positive constant capacity")
    jobs = []
    for member, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
        if model.constraints[member].enforcement_literal:
            continue
        if demand.vars or demand.offset != 1:
            raise ValueError("mandatory jobs must have unit demand")
        start, _ = _unit_start(model, member)
        if list(start.coeffs) != [1] or start.offset != 0:
            raise ValueError("mandatory jobs must start on an unshifted clock")
        jobs.append((member, start.vars[0]))
    if not jobs:
        raise ValueError("resource has no compulsory unit jobs")
    return jobs, capacity.offset


def _best_window(dates, capacity):
    best = None
    for release in sorted({r for r, _ in dates}):
        counts = Counter(d for r, d in dates if r >= release)
        count = 0
        for tail, frequency in sorted(counts.items(), reverse=True):
            count += frequency
            candidate = (release + tail - 1 + (count + capacity - 1) // capacity, count, release, tail)
            if best is None or candidate > best:
                best = candidate
    return best


def choice_window_bound(source, *, end, cumulative, exactly_one=()):
    """Certify a lower bound on an end clock by considering each choice in isolation.

    Indices refer to the supplied proto. All arms of each given unconditional
    exactly-one row are examined. No choices, dates or bounds are fixed in the
    source. Other constraints and optional resource members can be ignored.
    """
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)
    if type(end) is not int or not 0 <= end < len(model.variables):
        raise ValueError("invalid end clock")
    groups = tuple(exactly_one)
    for index in (cumulative, *groups):
        if type(index) is not int or not 0 <= index < len(model.constraints):
            raise ValueError("invalid source row index")
    jobs, capacity = _unit_jobs(model, cumulative)
    clocks = [clock for _, clock in jobs]
    conditional = _arcs(model)
    ordinary = conditional.pop(frozenset(), set())
    dates = _dates(model, end, ordinary, clocks)
    if dates is None:
        raise ValueError("unconditional clock differences contradict source domains")
    unconditioned = _best_window(dates, capacity)[0]
    cases = 0
    case_windows = []
    for index in groups:
        row = model.constraints[index]
        if not row.HasField("exactly_one") or row.enforcement_literal or not row.exactly_one.literals:
            raise ValueError("expected a nonempty unconditional exactly-one row")
        literals = list(row.exactly_one.literals)
        branches = []
        covers = []
        for i, literal in enumerate(literals):
            true = {literal} | {~v for j, v in enumerate(literals) if j != i}
            if any(~lit in true for lit in true):
                continue
            arcs = ordinary.union(*(terms for guards, terms in conditional.items() if guards <= true))
            result = _dates(model, end, arcs, clocks)
            if result is not None:
                branches.append(result)
                floor, count, release, tail = _best_window(result, capacity)
                covers.append(
                    {"literal": literal, "floor": floor, "count": count, "release": release, "finish_lag": tail}
                )
        if not branches:
            raise ValueError(f"every arm of row {index} contradicts source domains")
        case_windows.append({"row": index, "cases": covers, "floor": min(c["floor"] for c in covers)})
        cases += len(literals)
        # At least one branch holds. Retain the weakest branch for each
        # bound separately, then intersect with the previous source facts.
        for i, (release, tail) in enumerate(dates):
            dates[i] = max(release, min(b[i][0] for b in branches)), max(tail, min(b[i][1] for b in branches))
    floor, count, release, tail = _best_window(dates, capacity)
    cohort = [interval for (interval, _), (r, d) in zip(jobs, dates, strict=True) if r >= release and d >= tail]
    return {
        "source_sha256": sha256(data).hexdigest(),
        "end": end,
        "cumulative": cumulative,
        "exactly_one": list(groups),
        "cases": cases,
        "capacity": capacity,
        "unconditioned_window_floor": unconditioned,
        "window_floor": floor,
        "case_windows": case_windows,
        "end_floor": max(model.variables[end].domain[0], floor, *(group["floor"] for group in case_windows)),
        "release": release,
        "finish_lag": tail,
        "count": count,
        "intervals": cohort,
    }
