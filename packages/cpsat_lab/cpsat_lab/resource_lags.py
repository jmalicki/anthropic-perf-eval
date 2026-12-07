"""Discover and replay capacity-derived lags from the original CP-SAT model."""

from __future__ import annotations

from bisect import insort
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


ZERO = -1
INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
DISTANCE_CACHE_SIZE = 8


@dataclass(frozen=True)
class ResourceLagStep:
    """Claim target >= source + minimum_lag under the replay's conjunction."""

    source: int
    target: int
    resource_row: int
    minimum_lag: int
    release: int | None = None
    tail: int | None = None


@dataclass(frozen=True)
class ResourceLagWitness:
    """Source interval rows with issue clocks between source+release and target-tail."""

    step: ResourceLagStep
    release: int
    tail: int
    jobs: tuple[int, ...]
    capacity: int

    @property
    def proved_lag(self) -> int:
        return self.release + self.tail + (len(self.jobs) - 1) // self.capacity


@dataclass(frozen=True)
class ResourceLagDiscovery:
    """Replayable lags and work spent on the caller's shortlist."""

    steps: tuple[ResourceLagStep, ...]
    passes: int
    resource_checks: int
    converged: bool


def _known_values(model, guards):
    fixed = {
        index: var.domain[0]
        for index, var in enumerate(model.variables)
        if len(var.domain) == 2 and var.domain[0] == var.domain[1]
    }
    for lit in guards:
        if type(lit) is not int:
            raise ValueError("conjunction uses signed source Boolean literals")
        coord = lit if lit >= 0 else ~lit
        if coord >= len(model.variables):
            raise ValueError("conjunction uses signed source Boolean literals")
        domain = model.variables[coord].domain
        if domain[0] < 0 or domain[-1] > 1:
            raise ValueError("conjunction uses signed source Boolean literals")
        value = int(lit >= 0)
        if fixed.get(coord, value) != value:
            raise ValueError("contradictory conjunction")
        fixed[coord] = value
    return fixed


def _active(row, fixed):
    return all(fixed.get(lit if lit >= 0 else ~lit) == int(lit >= 0) for lit in row.enforcement_literal)


def _affine(expressions, fixed):
    terms = Counter()
    offset = 0
    for expr, multiplier in expressions:
        offset += multiplier * getattr(expr, "offset", 0)
        for var, coeff in zip(expr.vars, expr.coeffs, strict=True):
            if var in fixed:
                offset += multiplier * coeff * fixed[var]
            else:
                terms[var] += multiplier * coeff
    return {v: c for v, c in terms.items() if c}, offset


def _difference(terms):
    """Return the two indices of target - source, using ZERO for unary bounds."""
    if len(terms) == 1:
        ((var, coeff),) = terms.items()
        return (ZERO, var) if coeff == 1 else (var, ZERO) if coeff == -1 else None
    if len(terms) == 2 and set(terms.values()) == {-1, 1}:
        by_coeff = {c: v for v, c in terms.items()}
        return by_coeff[-1], by_coeff[1]
    return None


class _Paths:
    def __init__(self):
        self.outgoing = {}
        self.incoming = {}
        self._cache = {}

    def add(self, source, target, lag):
        neighbors = self.outgoing.setdefault(source, {})
        if target in neighbors and neighbors[target] >= lag:
            return
        neighbors[target] = lag
        self.incoming.setdefault(target, {})[source] = lag
        self._cache.clear()

    def distances(self, start, *, reverse):
        key = (start, reverse)
        if key in self._cache:
            return self._cache[key]
        graph = self.incoming if reverse else self.outgoing
        labels = {start: 0}
        depth = {start: 0}
        queue = deque([start])
        queued = {start}
        node_limit = len(self.outgoing.keys() | self.incoming.keys())
        while queue:
            source = queue.popleft()
            queued.remove(source)
            for target, lag in graph.get(source, {}).items():
                proposed = labels[source] + lag
                if target in labels and labels[target] >= proposed:
                    continue
                # A triggering walk that revisits a vertex must have increased
                # its prior label, witnessing a reachable positive cycle.
                depth[target] = depth[source] + 1
                if depth[target] >= node_limit:
                    raise ValueError("source paths contain a positive cycle under the conjunction")
                labels[target] = proposed
                if target not in queued:
                    queue.append(target)
                    queued.add(target)
        self._cache[key] = labels
        if len(self._cache) > DISTANCE_CACHE_SIZE:
            del self._cache[next(iter(self._cache))]
        return labels


def _paths(model, fixed):
    paths = _Paths()
    for index, var in enumerate(model.variables):
        lo, hi = (fixed[index], fixed[index]) if index in fixed else (var.domain[0], var.domain[-1])
        profiles = ((ZERO, index, lo), (index, ZERO, -hi))
        for source, target, lag in profiles:
            paths.add(source, target, lag)
    for row in model.constraints:
        if not _active(row, fixed):
            continue
        if row.HasField("linear"):
            terms, offset = _affine(((row.linear, 1),), fixed)
            domain = row.linear.domain
            if (
                not domain
                or not terms
                and not any(lo <= offset <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True))
            ):
                raise ValueError("source linear row contradicts the conjunction")
            coords = _difference(terms)
            if coords is not None:
                source, target = coords
                lo, hi = domain[0], domain[-1]
                if lo != INT64_MIN:
                    paths.add(source, target, lo - offset)
                if hi != INT64_MAX:
                    paths.add(target, source, offset - hi)
        elif row.HasField("lin_max"):
            for candidate in row.lin_max.exprs:
                terms, offset = _affine(((row.lin_max.target, 1), (candidate, -1)), fixed)
                if not terms and offset < 0:
                    raise ValueError("source maximum row contradicts the conjunction")
                coords = _difference(terms)
                if coords is not None:
                    paths.add(*coords, -offset)
    return paths


def _resource(model, index, fixed):
    if type(index) is not int or not 0 <= index < len(model.constraints):
        raise ValueError("resource_row must be an original constraint index")
    row = model.constraints[index]
    capacity = row.cumulative.capacity
    if not row.HasField("cumulative") or row.enforcement_literal or capacity.vars or capacity.offset <= 0:
        raise ValueError("expected an unconditional cumulative with positive constant capacity")
    jobs = {}
    for job, demand in zip(row.cumulative.intervals, row.cumulative.demands, strict=True):
        interval_row = model.constraints[job]
        demand_terms, demand_value = _affine(((demand, 1),), fixed)
        minimum = demand_value + sum(
            coefficient * model.variables[v].domain[0 if coefficient > 0 else -1]
            for v, coefficient in demand_terms.items()
        )
        if minimum < 0:
            raise ValueError("a cumulative demand can be negative under the replay bounds")
        if not _active(interval_row, fixed) or demand_terms or demand_value != 1:
            continue
        interval = interval_row.interval
        size_terms, size = _affine(((interval.size, 1),), fixed)
        start, offset = _affine(((interval.start, 1),), fixed)
        end, end_offset = _affine(((interval.end, 1),), fixed)
        if size_terms or size != 1 or end != start or end_offset != offset + 1:
            continue
        if not start:
            jobs[job] = ZERO, offset
        elif len(start) == 1:
            ((clock, coefficient),) = start.items()
            if coefficient == 1:
                jobs[job] = clock, offset
    return capacity.offset, jobs


def _best_window(jobs, capacity):
    """Test release thresholds and the tail ranks that add another tick."""
    by_release = sorted(jobs.values(), reverse=True)
    max_tail = max(tail for _, tail in by_release)
    tails = []
    best = None
    for index, (release, tail) in enumerate(by_release):
        if best is not None and release + max_tail + (len(jobs) - 1) // capacity <= best[0]:
            break
        insort(tails, -tail)
        if index + 1 < len(by_release) and by_release[index + 1][0] == release:
            continue
        for rank in range(0, len(tails), capacity):
            lag = release - tails[rank] + rank // capacity
            if best is None or lag > best[0]:
                best = lag, release, -tails[rank]
    return best[1:]


def _relative_job_windows(members, releases, tails):
    return {
        job: (releases[clock] + offset, tails[clock] - offset)
        for job, (clock, offset) in members.items()
        if clock in releases and clock in tails
    }


def _strongest_window_step(paths, before, after, resources):
    releases = paths.distances(before, reverse=False)
    tails = paths.distances(after, reverse=True)
    strongest = releases.get(after)
    best = None
    for index, (capacity, members) in resources:
        jobs = _relative_job_windows(members, releases, tails)
        if jobs:
            release, tail = _best_window(jobs, capacity)
            count = sum(r >= release and t >= tail for r, t in jobs.values())
            lag = release + tail + (count - 1) // capacity
            if strongest is None or lag > strongest:
                strongest = lag
                best = ResourceLagStep(before, after, index, lag, release, tail)
    return best


def _open_paths(source, guards):
    from ortools.sat import cp_model_pb2

    model = cp_model_pb2.CpModelProto.FromString(snapshot(source))
    load_model(model)
    fixed = _known_values(model, guards)
    return model, fixed, _paths(model, fixed)


def _valid_pair(before, after, model):
    return (
        type(before) is int
        and type(after) is int
        and ZERO <= before < len(model.variables)
        and ZERO <= after < len(model.variables)
        and before != after
    )


def discover_resource_lags(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    anchor_pairs: Iterable[tuple[int, int]],
    resource_rows: Iterable[int],
    guards: Iterable[int] = (),
    max_passes: int = 8,
    max_resource_checks: int | None = None,
) -> ResourceLagDiscovery:
    """Iterate resource-window improvements over a caller-specified shortlist.

    Source clock IDs and guards follow the replay API. In each pass, try the
    supplied resources for each pair in order. Install the strongest window
    found for that pair only if it improves its current difference-path bound.
    Later pairs can use it immediately. A resource check is one pair/cumulative
    window evaluation. A limit may stop a pass early; a result is converged
    only after a complete pass adds nothing. Limits do not invalidate the
    returned proof prefix. With no pairs or resources there is nothing to prove.
    """
    if type(max_passes) is not int or max_passes < 1:
        raise ValueError("max_passes must be a positive integer")
    if max_resource_checks is not None and (type(max_resource_checks) is not int or max_resource_checks < 1):
        raise ValueError("max_resource_checks must be a positive integer")
    model, fixed, paths = _open_paths(source, guards)
    pairs = {}
    for before, after in anchor_pairs:
        if not _valid_pair(before, after, model):
            raise ValueError("anchor pairs require distinct source endpoints")
        pairs[before, after] = None
    resources = {}
    for index in resource_rows:
        if type(index) is not int:
            raise ValueError("resource_row must be an original constraint index")
        if index not in resources:
            resources[index] = _resource(model, index, fixed)
    if not pairs or not resources:
        return ResourceLagDiscovery((), 0, 0, True)

    checks = 0
    steps = []
    for completed in range(max_passes):
        previous = len(steps)
        for before, after in pairs:
            if checks == max_resource_checks:
                return ResourceLagDiscovery(tuple(steps), completed, checks, False)
            allowed = (
                len(resources) if max_resource_checks is None else min(len(resources), max_resource_checks - checks)
            )
            best = _strongest_window_step(paths, before, after, islice(resources.items(), allowed))
            checks += allowed
            if best is not None:
                _install_discovered_lag(paths, best)
                steps.append(best)
            if allowed < len(resources):
                return ResourceLagDiscovery(tuple(steps), completed, checks, False)
        if len(steps) == previous:
            return ResourceLagDiscovery(tuple(steps), completed + 1, checks, True)
    return ResourceLagDiscovery(tuple(steps), max_passes, checks, False)


def _install_discovered_lag(paths, step):
    back = paths.distances(step.source, reverse=True).get(step.target)
    if back is not None and step.minimum_lag + back > 0:
        raise ValueError("the resource lag and source paths imply a positive cycle under the conjunction")
    paths.add(step.source, step.target, step.minimum_lag)


def replay_resource_lags(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    guards: Iterable[int] = (),
    steps: Iterable[ResourceLagStep],
) -> tuple[ResourceLagWitness, ...]:
    """Check each lag using source rows and previously checked lags under the same guards.

    Variable IDs are source coordinates, and -1 is the constant zero when used
    as an endpoint. For a step, each counted member must be a distinct mandatory
    unit issue with both a release and tail path. With n such members, the
    inclusive relative window needs ceil(n/capacity) ticks, so the lag follows
    from release + tail + ceil(n/capacity) - 1. Explicit release/tail values
    bypass the best-window scan. Only the claimed lag is exposed to later steps.
    """
    model, fixed, paths = _open_paths(source, guards)
    return _replay_steps(model, fixed, paths, steps)


def resource_lag_bound(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    before: int,
    after: int,
    guards: Iterable[int] = (),
    steps: Iterable[ResourceLagStep] = (),
) -> tuple[int, tuple[ResourceLagWitness, ...]]:
    """Return a checked lower bound on after - before and the replayed resource witnesses.

    Use ZERO (-1) for an absolute origin. Only rows implied under the supplied
    guards and independently replayed steps participate. Even an empty list of
    steps yields the bound from the supported source paths and finite domains.
    """
    model, fixed, paths = _open_paths(source, guards)
    if not _valid_pair(before, after, model):
        raise ValueError("bound requires two distinct source endpoints")
    witnesses = _replay_steps(model, fixed, paths, steps)
    return paths.distances(before, reverse=False)[after], witnesses


def _replay_steps(model, fixed, paths, steps):
    resources = {}
    checked = []
    for number, step in enumerate(steps):
        if not isinstance(step, ResourceLagStep):
            raise TypeError(f"step {number} must be a ResourceLagStep")
        if not _valid_pair(step.source, step.target, model) or type(step.minimum_lag) is not int:
            raise ValueError(f"step {number} requires distinct source endpoints and an integer lag")
        if (step.release is not None or step.tail is not None) and (
            type(step.release) is not int or type(step.tail) is not int
        ):
            raise ValueError(f"step {number} requires both explicit release and tail")
        if type(step.resource_row) is not int:
            raise ValueError("resource_row must be an original constraint index")
        if step.resource_row not in resources:
            resources[step.resource_row] = _resource(model, step.resource_row, fixed)
        capacity, members = resources[step.resource_row]
        releases = paths.distances(step.source, reverse=False)
        tails = paths.distances(step.target, reverse=True)
        jobs = _relative_job_windows(members, releases, tails)
        if not jobs:
            raise ValueError(f"step {number} has no supported mandatory jobs")
        if step.release is None:
            release, tail = _best_window(jobs, capacity)
        else:
            release, tail = step.release, step.tail
        included = tuple(sorted(job for job, (r, t) in jobs.items() if r >= release and t >= tail))
        if not included:
            raise ValueError(f"step {number} window has no supported mandatory jobs")
        witness = ResourceLagWitness(step, release, tail, included, capacity)
        if witness.proved_lag < step.minimum_lag:
            raise ValueError(f"step {number} claims lag {step.minimum_lag} but only {witness.proved_lag} is proved")
        checked.append(witness)
        paths.add(step.source, step.target, step.minimum_lag)
    return tuple(checked)
