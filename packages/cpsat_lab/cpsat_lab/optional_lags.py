"""Find optional unit-interval groups competing inside a clock-relative window."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


@dataclass(frozen=True)
class LanePath:
    interval: int
    release_rows: tuple[int, ...]
    deadline_rows: tuple[int, ...]


@dataclass(frozen=True)
class OptionalPairLag:
    """With both literals true, after >= before + 3. Indices refer to the input."""

    before: int
    after: int
    literals: tuple[int, int]
    paths: tuple[tuple[LanePath, ...], tuple[LanePath, ...]]


def _edges(model):
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for idx, row in enumerate(model.constraints):
        if not row.HasField("linear") or len(row.enforcement_literal) > 1:
            continue
        expr = row.linear
        if not expr.domain or len(expr.vars) != 2 or set(expr.coeffs) != {-1, 1} or expr.vars[0] == expr.vars[1]:
            continue
        plus, minus = expr.vars
        if expr.coeffs[0] == -1:
            plus, minus = minus, plus
        guard = next(iter(row.enforcement_literal), None)
        for u, v, lag in ((minus, plus, expr.domain[0]), (plus, minus, -expr.domain[-1])):
            if lag >= 0:
                outgoing[u].append((v, lag, guard, idx))
                incoming[v].append((u, lag, guard, idx))
    return incoming, outgoing


def _endpoints(issue, guard, graph, *, backwards):
    # Walk release paths in reverse and deadline paths forward. In source
    # order both have one positive edge followed by zero-lag edges.
    queue = deque([(issue, ())])
    visited = {issue}
    endpoints = {}
    while queue:
        clock, path = queue.popleft()
        for other, lag, lit, idx in graph[clock]:
            if lit is not None and lit != guard:
                continue
            if backwards:
                next_path = (idx, *path)
                if lag > 0:
                    endpoints.setdefault(other, next_path)
                    continue
            else:
                if (not path and lag == 0) or (path and lag > 0):
                    continue
                next_path = (*path, idx)
                endpoints.setdefault(other, next_path)
            if other not in visited:
                visited.add(other)
                queue.append((other, next_path))
    return endpoints


@dataclass(frozen=True)
class OptionalWindow:
    """If after - before <= 2, the selected groups share at most one issue tick."""

    before: int
    after: int
    capacity: int
    groups: tuple[tuple[int, tuple[LanePath, ...]], ...]
    source_sha256: str

    def pairs(self) -> Iterator[OptionalPairLag]:
        """Pairs whose joint selection requires after >= before + 3."""
        for (a, first), (b, second) in combinations(self.groups, 2):
            if a != ~b and len(first) + len(second) > self.capacity:
                yield OptionalPairLag(self.before, self.after, (a, b), (first, second))


def find_optional_windows(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto, *, cumulative: int
) -> list[OptionalWindow]:
    """Discover pairs of signed presence literals whose joint selection needs two issue ticks.

    Each group consists of supported unit-size, unit-demand intervals carrying
    one shared literal in the selected cumulative. Discover a common release
    and deadline via positive difference rows followed by zero-lag chains. Each
    path guard must follow from the presence literal of the group.
    """
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    source_hash = sha256(data).hexdigest()
    model = cp_model_pb2.CpModelProto.FromString(data)
    if type(cumulative) is not int or not 0 <= cumulative < len(model.constraints):
        raise ValueError("cumulative must be an original constraint index")
    row = model.constraints[cumulative]
    resource = row.cumulative
    if (
        not row.HasField("cumulative")
        or row.enforcement_literal
        or resource.capacity.vars
        or resource.capacity.offset < 1
    ):
        raise ValueError("expected an unguarded cumulative with positive constant capacity")
    load_model(model)
    capacity = resource.capacity.offset
    jobs_by_guard = defaultdict(dict)
    for idx, demand in zip(resource.intervals, resource.demands, strict=True):
        item = model.constraints[idx]
        unit = item.interval
        if (
            len(item.enforcement_literal) == 1
            and not demand.vars
            and demand.offset == 1
            and not unit.size.vars
            and unit.size.offset == 1
            and len(unit.start.vars) == 1
            and list(unit.start.coeffs) == [1]
            and unit.start.offset == 0
            and unit.end.vars == unit.start.vars
            and unit.end.coeffs == unit.start.coeffs
            and unit.end.offset == 1
        ):
            # Count distinct intervals once, even if the cumulative repeats a member.
            jobs_by_guard[item.enforcement_literal[0]][idx] = unit.start.vars[0]

    incoming, outgoing = _edges(model)
    windows = defaultdict(dict)
    for guard, jobs in jobs_by_guard.items():
        if len(jobs) > capacity:
            continue
        releases, deadlines = [], []
        for issue in jobs.values():
            releases.append(_endpoints(issue, guard, incoming, backwards=True))
            deadlines.append(_endpoints(issue, guard, outgoing, backwards=False))
        common_releases = set.intersection(*(set(paths) for paths in releases))
        common_deadlines = set.intersection(*(set(paths) for paths in deadlines))
        for before in common_releases:
            for after in common_deadlines:
                if before != after:
                    windows[before, after][guard] = tuple(
                        LanePath(idx, rel[before], end[after])
                        for idx, rel, end in zip(jobs, releases, deadlines, strict=True)
                    )
    result = []
    for (before, after), proofs in sorted(windows.items()):
        # The largest three include the largest eligible partner, if one exists:
        # only the group's own literal and its complement are ineligible.
        largest = sorted(proofs, key=lambda lit: len(proofs[lit]), reverse=True)[:3]
        groups = tuple(
            (lit, proofs[lit])
            for lit in sorted(proofs)
            if any(other not in (lit, ~lit) and len(proofs[lit]) + len(proofs[other]) > capacity for other in largest)
        )
        if groups:
            result.append(OptionalWindow(before, after, capacity, groups, source_hash))
    return result


def find_optional_pair_lags(source, *, cumulative: int) -> list[OptionalPairLag]:
    """Expand discovered windows into their individual pairwise implications."""
    return [pair for window in find_optional_windows(source, cumulative=cumulative) for pair in window.pairs()]
