"""Replay weighted issue-window counts across binary native implementations."""

from collections import defaultdict, deque
from dataclasses import dataclass
from functools import lru_cache

from cpsat_lab.choice_windows import _arcs
from cpsat_lab.clock_lags import project_bounded_lags


@dataclass(frozen=True)
class Issue:
    interval: int
    clock: int
    weight: int


@dataclass
class Window:
    release: int
    tail: int
    capacity: int
    common: int
    prices: dict[int, int]
    members: dict[int | None, tuple[Issue, ...]]
    binary_minimum: dict[int, int]
    choice_minimum: dict[tuple[int, int], int]


def _intervals(model, resources):
    capacity = 0
    groups = defaultdict(list)
    seen = set()
    for index, weight in resources.items():
        if not 0 <= index < len(model.constraints) or type(weight) is not int or weight <= 0:
            raise ValueError("expected positive integer weights on source cumulative rows")
        row = model.constraints[index]
        resource = row.cumulative
        if (
            not row.HasField("cumulative")
            or row.enforcement_literal
            or resource.capacity.vars
            or resource.capacity.offset <= 0
        ):
            raise ValueError("expected unconditional cumulative rows of constant positive capacity")
        capacity += weight * resource.capacity.offset
        for i, demand in zip(resource.intervals, resource.demands, strict=True):
            row = model.constraints[i]
            it = row.interval
            if (
                i in seen
                or not row.HasField("interval")
                or len(row.enforcement_literal) > 1
                or demand.vars
                or demand.offset != 1
                or it.size.vars
                or it.size.offset != 1
                or list(it.start.coeffs) != [1]
                or it.start.offset != 0
                or it.end.vars != it.start.vars
                or it.end.coeffs != it.start.coeffs
                or it.end.offset != 1
            ):
                raise ValueError(f"expected a distinct unit interval with an unshifted clock at row {i}")
            seen.add(i)
            literal = next(iter(row.enforcement_literal), None)
            groups[literal].append(Issue(i, it.start.vars[0], weight))
    return capacity, groups


def _choices(model, row_indices, binary):
    def boolean(var):
        return 0 <= var < len(model.variables) and list(model.variables[var].domain) == [0, 1]

    seen = set()
    for var in binary:
        if var in seen or not boolean(var):
            raise ValueError("expected distinct source Boolean indices")
        seen.add(var)
    pairs = []
    for row_index in row_indices:
        if not 0 <= row_index < len(model.constraints):
            raise ValueError("expected source exactly-one indices")
        row = model.constraints[row_index]
        lits = tuple(row.exactly_one.literals)
        if (
            not row.HasField("exactly_one")
            or row.enforcement_literal
            or len(lits) != 2
            or lits[0] == lits[1]
            or any(var in seen or not boolean(var) for var in lits)
        ):
            raise ValueError("expected disjoint unconditional exactly-one rows of two positive literals")
        pairs.append(lits)
        seen.update(lits)
    return pairs


def _relax(graph, values, limit, pending, extra):
    while pending:
        source = pending.popleft()
        distance = values[source]
        for edges in (graph.get(source, ()), extra.get(source, ())):
            for target, lag in edges:
                proposed = min(limit, distance + lag)
                if proposed > values[target]:
                    values[target] = proposed
                    pending.append(target)


def _dates(model, arcs, end, limit, pairs, *, reverse):
    common = defaultdict(dict)
    guarded = defaultdict(list)
    for guards, edges in arcs.items():
        for source, target, lag in edges:
            if lag < 0:
                continue
            if reverse:
                source, target = target, source
            if not guards:
                common[source][target] = max(lag, common[source].get(target, 0))
            else:
                for literal in guards:
                    guarded[literal].append((guards, source, target, lag))
    graph = {source: tuple(neighbors.items()) for source, neighbors in common.items()}
    if reverse:
        dates = [-1] * len(model.variables)
        dates[end] = 0
        pending = deque([end])
    else:
        dates = [min(var.domain[0], limit) for var in model.variables]
        pending = deque(graph)
    _relax(graph, dates, limit, pending, {})

    @lru_cache(maxsize=None)
    def overlay(assumptions):
        extra = defaultdict(list)
        queue = deque()

        class Overlay(dict):
            def __missing__(self, key):
                return dates[key]

        changed = Overlay()
        for literal in assumptions:
            for guards, source, target, lag in guarded.get(literal, ()):
                if not guards <= assumptions:
                    continue
                extra[source].append((target, lag))
                if dates[source] >= 0:
                    proposed = min(limit, dates[source] + lag)
                    if proposed > changed[target]:
                        changed[target] = proposed
                        queue.append(target)
        _relax(graph, changed, limit, queue, extra)
        return changed

    # Join each choice separately before conditioning individual issue dates.
    # The weaker result of its two exhaustive arms is unconditional.
    joined = {}
    for a, b in pairs:
        left = overlay(frozenset((a, ~b)))
        right = overlay(frozenset((b, ~a)))
        for index in left.keys() & right.keys():
            weaker = min(left[index], right[index])
            joined[index] = max(weaker, joined.get(index, dates[index]))
    for index, date in joined.items():
        dates[index] = date
    _relax(graph, dates, limit, deque(joined), {})
    overlay.cache_clear()

    def eligible(clock, assumptions):
        return dates[clock] >= limit or overlay(assumptions).get(clock, -1) >= limit

    return eligible


def inventory(model, *, end, resources, exactly_one, binary_groups, clocks=(), release=1, tails=(2, 3, 4)):
    """Count source intervals provably issued within [release, end - tail].

    resources maps cumulative row IDs to positive weights. exactly_one gives
    disjoint binary choice row IDs. binary_groups gives independent counting
    keys whose two signs cover all assignments. Optional intervals with other
    guards receive no credit. clocks lists source variable IDs for projecting
    bounded clock differences with extra terms.
    """
    if type(end) is not int or not 0 <= end < len(model.variables):
        raise ValueError("expected a source end clock")
    tails = tuple(tails)
    binary_groups = tuple(binary_groups)
    if any(type(limit) is not int or limit < 0 for limit in (release, *tails)):
        raise ValueError("issue release and tail thresholds must be nonnegative integers")
    capacity, groups = _intervals(model, resources)
    pairs = _choices(model, exactly_one, binary_groups)
    active = {a: frozenset((a, ~b)) for pair in pairs for a, b in (pair, pair[::-1])}
    arcs = _arcs(model)
    if clocks:
        for lag in project_bounded_lags(model, clocks=clocks):
            arcs[frozenset(lag.guards)].add((lag.before, lag.after, lag.minimum_delay))
    forward = _dates(model, arcs, end, release, pairs, reverse=False)
    windows = {}
    for tail in tails:
        backward = _dates(model, arcs, end, tail, pairs, reverse=True)
        members = {}
        for literal, issues in groups.items():
            assumptions = frozenset() if literal is None else active.get(literal, frozenset((literal,)))
            members[literal] = tuple(
                issue for issue in issues if forward(issue.clock, assumptions) and backward(issue.clock, assumptions)
            )
        weight = {lit: sum(issue.weight for issue in issues) for lit, issues in members.items()}
        binary_min = {var: min(weight.get(var, 0), weight.get(~var, 0)) for var in binary_groups}
        choice_min = {pair: min(weight.get(pair[0], 0), weight.get(pair[1], 0)) for pair in pairs}
        prices = {}
        for pair, minimum in choice_min.items():
            for literal in pair:
                extra = weight.get(literal, 0) - minimum
                if extra:
                    prices[literal] = extra
        common = weight.get(None, 0) + sum(binary_min.values()) + sum(choice_min.values())
        windows[tail] = Window(release, tail, capacity, common, prices, members, binary_min, choice_min)
    return windows
