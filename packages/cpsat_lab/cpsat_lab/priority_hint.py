"""Construct and check issue calendars from a solver model's own hints and precedence rows."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import heapq

from ._model import load_model, snapshot, validate_budget


@dataclass(frozen=True)
class PriorityHint:
    """The input optimization problem with a new complete hint on successful completion."""

    model: bytes
    assignment: tuple[int, ...]
    report: dict


def _resource_jobs(proto, rows, values):
    jobs = defaultdict(Counter)
    capacities = {}
    for index in rows:
        if type(index) is not int or not 0 <= index < len(proto.constraints) or index in capacities:
            raise ValueError("expected distinct valid cumulative indices")
        row = proto.constraints[index]
        resource = row.cumulative
        if (
            not row.HasField("cumulative")
            or row.enforcement_literal
            or resource.capacity.vars
            or resource.capacity.offset <= 0
        ):
            raise ValueError("expected an unconditional cumulative with positive constant capacity")
        capacities[index] = resource.capacity.offset
        for member, demand in zip(resource.intervals, resource.demands, strict=True):
            item = proto.constraints[member]
            event = item.interval
            start = event.start
            if (
                not item.HasField("interval")
                or list(start.coeffs) != [1]
                or start.offset
                or event.end.vars != start.vars
                or event.end.coeffs != start.coeffs
                or event.end.offset != 1
                or event.size.vars
                or event.size.offset != 1
                or demand.vars
                or demand.offset < 0
            ):
                raise ValueError("expected unit issues on unshifted clock variables with constant nonnegative demands")
            for lit in item.enforcement_literal:
                if values.get(max(lit, ~lit)) not in (0, 1):
                    raise ValueError("issue membership needs an assigned presence literal")
            if demand.offset and _active(item, values):
                jobs[start.vars[0]][index] += demand.offset
    return jobs, capacities


def _active(row, values):
    return all(values.get(max(lit, ~lit)) == int(lit >= 0) for lit in row.enforcement_literal)


def _in_domain(domain, value):
    return any(lo <= value <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True))


def _precedences(proto, jobs, values):
    """Contract scalar timing auxiliaries between the nearest resource clocks."""
    incoming = defaultdict(dict)
    bits = {
        i: v
        for i, v in values.items()
        if i not in jobs and 0 <= proto.variables[i].domain[0] <= proto.variables[i].domain[-1] <= 1
    }

    def arc(u, v, lag):
        if u != v and lag >= 0:
            incoming[v][u] = max(incoming[v].get(u, 0), lag)

    for row in proto.constraints:
        if not _active(row, values):
            continue
        if row.HasField("lin_max"):
            maximum = row.lin_max
            if list(maximum.target.coeffs) == [1]:
                for expr in maximum.exprs:
                    if list(expr.coeffs) == [1]:
                        arc(expr.vars[0], maximum.target.vars[0], expr.offset - maximum.target.offset)
        elif row.HasField("linear"):
            expr = row.linear
            if not expr.domain:
                continue
            offset = 0
            terms = Counter()
            for var, coefficient in zip(expr.vars, expr.coeffs, strict=True):
                if var in bits:
                    offset += coefficient * bits[var]
                else:
                    terms[var] += coefficient
            pair = sorted((coeff, var) for var, coeff in terms.items() if coeff)
            if len(pair) != 2 or pair[0][0] != -1 or pair[1][0] != 1:
                continue
            u, v = pair[0][1], pair[1][1]
            if expr.domain[0] != -(1 << 63):
                arc(u, v, expr.domain[0] - offset)
            if expr.domain[-1] != (1 << 63) - 1:
                arc(v, u, offset - expr.domain[-1])

    # Stop at the first actual issue on each path. Scratch size/last-use
    # variables that feed no issue clock do not participate in this graph.
    auxiliary = {}
    pending = [u for v in jobs for u in incoming[v] if u not in jobs]
    while pending:
        u = pending.pop()
        if u not in auxiliary:
            auxiliary[u] = [v for v in incoming[u] if v not in jobs]
            pending.extend(auxiliary[u])
    nearest = {}

    def predecessors(node):
        result = {}
        for u, lag in incoming[node].items():
            if u in jobs:
                result[u] = max(result.get(u, 0), lag)
            else:
                for j, distance in nearest[u].items():
                    result[j] = max(result.get(j, 0), lag + distance)
        return result

    for node in TopologicalSorter(auxiliary).static_order():
        nearest[node] = predecessors(node)
    before = {i: predecessors(i) for i in jobs}
    after = {i: {} for i in jobs}
    for i, predecessors_of_i in before.items():
        # A zero-lag path from a clock through an equal auxiliary back to
        # itself is tautological. A positive return path still signals a cycle.
        if predecessors_of_i.get(i) == 0:
            del predecessors_of_i[i]
        for j, lag in predecessors_of_i.items():
            after[j][i] = lag
    return before, after


def _place(order, release, demand, capacity, before, after, priority, tie):
    remaining = {i: len(before[i]) for i in order}
    ready = [(priority[i], tie[i], i) for i in order if not remaining[i]]
    heapq.heapify(ready)
    occupied = defaultdict(Counter)
    dates = release.copy()
    while ready:
        _, _, i = heapq.heappop(ready)
        tick = dates[i]
        while any(occupied[e][tick] + amount > capacity[e] for e, amount in demand[i].items()):
            tick += 1
        dates[i] = tick
        for e, amount in demand[i].items():
            occupied[e][tick] += amount
        for j, delay in after[i].items():
            dates[j] = max(dates[j], tick + delay)
            remaining[j] -= 1
            if not remaining[j]:
                heapq.heappush(ready, (priority[j], tie[j], j))
    return dates


def _proposals(proto, jobs, capacities, hinted_jobs, guide, before, after):
    order = tuple(TopologicalSorter(before).static_order())
    release = {}
    reference = {}
    for i in order:
        lo = proto.variables[i].domain[0]
        release[i] = max((release[j] + d for j, d in before[i].items()), default=lo)
        release[i] = max(release[i], lo)
        estimate = max((reference[j] + d for j, d in before[i].items()), default=lo)
        reference[i] = max(release[i], estimate, guide.get(i, lo) if i in hinted_jobs else lo)
    tail = {}
    for i in reversed(order):
        tail[i] = max((tail[j] + d for j, d in after[i].items()), default=0)
    by_tail = {i: -tail[i] for i in order}
    by_release = {i: -release[i] for i in order}
    for label, priority in (("hint", reference), ("hint_minus_tail", {i: reference[i] - tail[i] for i in order})):
        dates = _place(order, release, jobs, capacities, before, after, priority, by_tail)
        yield label, dates
        reverse = _place(order, tail, jobs, capacities, after, before, {i: -d for i, d in dates.items()}, by_release)
        yield (
            label + "_justified",
            _place(order, release, jobs, capacities, before, after, {i: -d for i, d in reverse.items()}, by_tail),
        )


def prepare_priority_hint(source, *, cumulatives, assume=(), completion_budget=1):
    """Make a proposal on selected resources and pass its dates to the entire source for completion.

    Requires a unit-coefficient end-time minimization. Each checked completion
    keeps the supplied assumptions and original issue membership. The model
    returned for optimization retains its original objective and all choices.
    """
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    validate_budget(completion_budget)
    raw = snapshot(source)
    src = cp_model_pb2.CpModelProto.FromString(raw)
    load_model(src)
    obj = src.objective
    if (
        not src.HasField("objective")
        or list(obj.coeffs) != [1]
        or obj.offset
        or obj.scaling_factor not in (0, 1)
        or obj.domain
    ):
        raise ValueError("expected an integer, unit-coefficient end-time minimization")
    end = obj.vars[0]
    guide = dict(zip(src.solution_hint.vars, src.solution_hint.values, strict=True))
    guide.update(
        (i, v.domain[0]) for i, v in enumerate(src.variables) if len(v.domain) == 2 and v.domain[0] == v.domain[1]
    )
    fixed = {}
    for lit in assume:
        if type(lit) is not int or not 0 <= max(lit, ~lit) < len(src.variables):
            raise ValueError("invalid signed literal")
        var = max(lit, ~lit)
        domain = src.variables[var].domain
        val = int(lit >= 0)
        if domain[0] < 0 or domain[-1] > 1 or not domain[0] <= val <= domain[-1] or fixed.get(var, val) != val:
            raise ValueError("expected consistent Boolean assumptions")
        fixed[var] = val
    choices = guide | fixed
    rows = tuple(cumulatives)
    jobs, capacities = _resource_jobs(src, rows, choices)
    # A newly enabled issue has no meaningful old date, even if its inactive
    # clock happened to receive a value in the old hint.
    membership = {
        max(lit, ~lit)
        for idx in rows
        for member in src.constraints[idx].cumulative.intervals
        for lit in src.constraints[member].enforcement_literal
    }
    known_old = all(guide.get(v) in (0, 1) for v in membership)
    hinted_jobs = _resource_jobs(src, rows, guide)[0] if known_old else {}
    for v in membership:
        fixed[v] = choices[v]
    report = {"issue_clocks": len(jobs), "proposals": {}, "completion_deterministic_time": 0.0}

    def skip(status):
        return PriorityHint(raw, (), {**report, "status": status})

    if not jobs or any(amount > capacities[e] for counts in jobs.values() for e, amount in counts.items()):
        return skip("NO_CALENDAR")
    best = None
    try:
        before, after = _precedences(src, jobs, choices)
        for name, dates in _proposals(src, jobs, capacities, hinted_jobs, guide, before, after):
            finish = max(dates.values()) + 1
            report["proposals"][name] = finish
            if (best is None or finish < best[0]) and all(
                _in_domain(src.variables[i].domain, tick) for i, tick in dates.items()
            ):
                best = finish, name, dates
    except CycleError:
        return skip("CYCLIC_PROJECTION")
    if best is None:
        return skip("OUT_OF_DOMAIN")
    finish, name, dates = best
    # The old end hint is an aspiration only on its original membership.
    # A tentative value never becomes a bound in the returned optimizer.
    cap = finish
    if end in guide and all(guide.get(i) == value for i, value in fixed.items()):
        cap = min(cap, guide[end])
    end_domain = src.variables[end].domain
    if cap < end_domain[0]:
        return skip("OUT_OF_DOMAIN")
    checker = cp_model_pb2.CpModelProto()
    checker.CopyFrom(src)
    checker.ClearField("objective")
    checker.ClearField("solution_hint")
    model = load_model(checker)
    for i, value in [*fixed.items(), *dates.items()]:
        model.add(model.get_int_var_from_proto_index(i) == value)
    if cap < end_domain[-1]:
        model.add(model.get_int_var_from_proto_index(end) <= cap)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = completion_budget
    status = solver.solve(model)
    report.update(
        selected=name,
        completion_deterministic_time=solver.response_proto.deterministic_time,
        status=solver.status_name(status),
    )
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return PriorityHint(raw, (), report)
    assignment = tuple(solver.response_proto.solution)
    report["incumbent"] = assignment[end]
    src.ClearField("solution_hint")
    src.solution_hint.vars.extend(range(len(assignment)))
    src.solution_hint.values.extend(assignment)
    return PriorityHint(src.SerializeToString(deterministic=True), assignment, report)
