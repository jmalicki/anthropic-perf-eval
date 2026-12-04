"""Filter optional windows using unguarded source differences and raw domains."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from heapq import heappop, heappush
from itertools import chain

from ._model import snapshot
from .optional_lags import OptionalWindow

_MIN, _MAX = -(1 << 63), (1 << 63) - 1


@dataclass(frozen=True)
class OptionalWindowScreen:
    """Classification in input order within each category."""

    path_and_domain: tuple[OptionalWindow, ...]
    path_only: tuple[OptionalWindow, ...]
    domain_only: tuple[OptionalWindow, ...]
    survives: tuple[OptionalWindow, ...]
    source_arcs: int
    source_negative_arcs: int


def _validate_index(index, size):
    if type(index) is not int or not 0 <= index < size:
        raise ValueError(f"invalid original clock index {index!r}")


def _source_arcs(model):
    """Keep the strongest finite lower lag for each directed clock pair."""
    arcs = defaultdict(dict)
    size = len(model.variables)
    for row in model.constraints:
        if not row.HasField("linear") or row.enforcement_literal:
            continue
        expr = row.linear
        if not expr.domain or len(expr.vars) != 2 or list(expr.coeffs) not in ([1, -1], [-1, 1]):
            continue
        plus, minus = expr.vars
        _validate_index(plus, size)
        _validate_index(minus, size)
        if plus == minus:
            continue
        if len(expr.domain) < 2 or len(expr.domain) % 2 or expr.domain[0] > expr.domain[-1]:
            raise ValueError("invalid source difference domain")
        if expr.coeffs[0] == -1:
            plus, minus = minus, plus
        lo, hi = expr.domain[0], expr.domain[-1]
        if lo != _MIN:
            arcs[minus][plus] = max(arcs[minus].get(plus, _MIN), lo)
        if hi != _MAX:
            arcs[plus][minus] = max(arcs[plus].get(minus, _MIN), -hi)
    return arcs


def _slack_graph(arcs, potential):
    """Use a feasible potential to retain negative lags as nonnegative slacks."""
    graph = {}
    for before, targets in arcs.items():
        graph[before] = {}
        for after, lag in targets.items():
            slack = potential[after] - potential[before] - lag
            if slack < 0:
                raise ValueError(f"potential violates source difference {before} -> {after} with lag {lag}")
            graph[before][after] = slack
    return graph


def _linked_targets(before, afters, graph, potential, minimum_lag):
    """Path lag equals the endpoint potential difference minus total slack."""
    limits = {after: potential[after] - potential[before] - minimum_lag for after in afters}
    remaining = {after for after, limit in limits.items() if limit >= 0}
    if not remaining:
        return set()
    ceiling = max(limits.values())
    distance = {before: 0}
    queue = [(0, before)]
    found = set()
    while queue and remaining:
        cost, clock = heappop(queue)
        if cost != distance[clock]:
            continue
        if clock in remaining:
            remaining.remove(clock)
            if cost <= limits[clock]:
                found.add(clock)
        for follower, step in graph.get(clock, {}).items():
            proposal = cost + step
            if proposal <= ceiling and proposal < distance.get(follower, ceiling + 1):
                distance[follower] = proposal
                heappush(queue, (proposal, follower))
    return found


def screen_optional_windows(
    source,
    *,
    windows: Iterable[OptionalWindow],
    potential: Sequence[int],
    minimum_lag: int = 3,
) -> OptionalWindowScreen:
    """Find endpoint separations already implied by a source path or raw domains.

    A potential has one coordinate per original variable. Referenced coordinates
    must be integers and satisfy the unconditional difference graph. The potential
    need not satisfy variable domains or the whole source model. Both finite sides
    of supported difference rows contribute, including negative lags. The filter
    binds each window to the supplied source digest and uses its original endpoint
    indices. It does not validate the optional-interval evidence or append constraints.
    """
    from ortools.sat import cp_model_pb2

    if type(minimum_lag) is not int:
        raise ValueError("minimum lag must be an integer")
    raw = snapshot(source)
    digest = sha256(raw).hexdigest()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    size = len(model.variables)
    potential = tuple(potential)
    if len(potential) != size:
        raise ValueError("expected one potential coordinate per source variable")
    windows = tuple(windows)
    targets = defaultdict(set)
    for window in windows:
        if not isinstance(window, OptionalWindow):
            raise TypeError("expected an OptionalWindow")
        if window.source_sha256 != digest:
            raise ValueError("optional window belongs to a different source model")
        _validate_index(window.before, size)
        _validate_index(window.after, size)
        if window.before == window.after:
            raise ValueError("expected distinct window clocks")
        for index in (window.before, window.after):
            domain = model.variables[index].domain
            if len(domain) < 2 or len(domain) % 2 or domain[0] > domain[-1]:
                raise ValueError("invalid original endpoint domain")
        targets[window.before].add(window.after)
    arcs = _source_arcs(model)
    referenced = set(targets).union(arcs)
    for next_clocks in chain(targets.values(), arcs.values()):
        referenced.update(next_clocks)
    if any(type(potential[index]) is not int for index in referenced):
        raise ValueError("referenced potential coordinates must be integers")
    graph = _slack_graph(arcs, potential)
    proved = {
        before: _linked_targets(before, afters, graph, potential, minimum_lag) for before, afters in targets.items()
    }
    grouped = defaultdict(list)
    for window in windows:
        before, after = window.before, window.after
        by_path = after in proved[before]
        by_domain = model.variables[after].domain[0] - model.variables[before].domain[-1] >= minimum_lag
        grouped[by_path, by_domain].append(window)
    return OptionalWindowScreen(
        path_and_domain=tuple(grouped[True, True]),
        path_only=tuple(grouped[True, False]),
        domain_only=tuple(grouped[False, True]),
        survives=tuple(grouped[False, False]),
        source_arcs=sum(len(others) for others in arcs.values()),
        source_negative_arcs=sum(lag < 0 for others in arcs.values() for lag in others.values()),
    )
