"""Model one of several independently witnessed unit-resource schedules."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ortools.sat.python import cp_model


@dataclass(frozen=True)
class UnitAlternative:
    """One unit issue per index, with nonnegative start-to-start delays."""

    resources: Sequence[str]
    lags: Sequence[tuple[int, int, int]]
    witness: Sequence[int]


@dataclass(frozen=True)
class UnitAlternativeModel:
    model: cp_model.CpModel
    selected: tuple[cp_model.IntVar, ...]
    starts: tuple[tuple[cp_model.IntVar, ...], ...]
    end: cp_model.IntVar
    horizon: int
    common_floor: int


def _check_schedule(resources, lags, starts, capacities):
    count = len(resources)
    if not count or len(starts) != count:
        raise ValueError("every alternative needs a nonempty complete schedule")
    if any(type(tick) is not int or tick < 0 for tick in starts):
        raise ValueError("issue dates must be nonnegative integers")
    if any(resource not in capacities for resource in resources):
        raise ValueError("each issue needs a known resource")
    occupancy = Counter(zip(resources, starts, strict=True))
    if any(n > capacities[resource] for (resource, _), n in occupancy.items()):
        raise ValueError("witness exceeds resource capacity")
    for a, b, lag in lags:
        if not all(type(x) is int for x in (a, b, lag)) or not (0 <= a < count and 0 <= b < count and lag >= 0):
            raise ValueError("expected in-range issue indices and a nonnegative lag")
        if starts[b] < starts[a] + lag:
            raise ValueError("witness violates precedence")
    return max(starts) + 1


def _longest_paths(edges, order, initial):
    # Feasible witness dates bound all updates, including in zero-delay
    # cycles. Starting in witness order propagates most edges in one pass.
    lengths = [initial] * len(edges)
    pending = deque(order)
    queued = set(pending)
    while pending:
        before = pending.popleft()
        queued.remove(before)
        for after, lag in edges[before]:
            bound = lengths[before] + lag
            if bound <= lengths[after]:
                continue
            lengths[after] = bound
            if after not in queued:
                pending.append(after)
                queued.add(after)
    return lengths


def _windows(arm):
    successors = [[] for _ in arm.resources]
    predecessors = [[] for _ in arm.resources]
    for before, after, lag in arm.lags:
        successors[before].append((after, lag))
        predecessors[after].append((before, lag))
    order = sorted(range(len(arm.resources)), key=arm.witness.__getitem__)
    return _longest_paths(successors, order, 0), _longest_paths(predecessors, reversed(order), 1)


def build_unit_alternatives(
    alternatives: Sequence[UnitAlternative],
    capacities: Mapping[str, int],
    *,
    separate_blocks: bool = True,
    precedence_domains: bool = True,
    forced: int | None = None,
) -> UnitAlternativeModel:
    """Build an exact makespan model for a choice of complete unit schedules.

    Each arm owns its issue dates and resources. An arm's witness must be
    executable by itself. With separate blocks, unused arms can use their
    witnesses while the chosen arm optimizes against the shared objective.
    The returned clocks of unused arms have no scheduling meaning. Do not
    add constraints between private arms or bind an unused arm to the end.
    Turning off precedence domains widens issue-clock domains for comparison.
    The lag rows and common objective floor stay in the model.
    """
    from ortools.sat.python import cp_model

    if not alternatives:
        raise ValueError("need at least one alternative")
    if forced is not None and (type(forced) is not int or not 0 <= forced < len(alternatives)):
        raise ValueError("forced alternative must be an index")
    if any(type(n) is not int or n <= 0 for n in capacities.values()):
        raise ValueError("resource capacity must be a positive integer")
    ends = [_check_schedule(arm.resources, arm.lags, arm.witness, capacities) for arm in alternatives]
    horizon = max(ends)
    if horizon >= (1 << 61):
        raise ValueError("witness horizon is too large for CP-SAT arithmetic")
    windows = [_windows(arm) for arm in alternatives]
    floors = [max(h + t for h, t in zip(heads, tails, strict=True)) for heads, tails in windows]
    common = floors[forced] if forced is not None else min(floors)
    picked = forced if forced is not None else min(range(len(ends)), key=ends.__getitem__)
    model = cp_model.CpModel()
    selected = tuple(model.new_bool_var(f"arm-{i}") for i in range(len(alternatives)))
    model.add_exactly_one(selected)
    if forced is not None:
        model.add(selected[forced] == 1)
    end = model.new_int_var(common, horizon, "end")
    model.minimize(end)
    starts = []
    shared = defaultdict(list)
    for i, (arm, (heads, tails), literal) in enumerate(zip(alternatives, windows, selected, strict=True)):
        model.add_hint(literal, int(i == picked))
        calendars = defaultdict(list) if separate_blocks else shared
        if separate_blocks:
            arm_end = model.new_int_var(floors[i], horizon, f"end-{i}")
            model.add(arm_end <= end).only_enforce_if(literal)
            model.add_hint(arm_end, ends[i])
        dates = []
        for j, (head, tail, resource, witness) in enumerate(zip(heads, tails, arm.resources, arm.witness, strict=True)):
            if separate_blocks:
                lo, hi = (head, horizon - tail) if precedence_domains else (0, horizon - 1)
                date = model.new_int_var(lo, hi, f"t{i}-{j}")
                model.add(date + tail <= arm_end)
                interval = model.new_fixed_size_interval_var(date, 1, "issue")
            else:
                supported = [[0, 0], [head, horizon - tail]] if precedence_domains else [[0, horizon - 1]]
                domain = cp_model.Domain.from_intervals(supported)
                date = model.new_int_var_from_domain(domain, f"t{i}-{j}")
                if head:
                    model.add(date >= head).only_enforce_if(literal)
                model.add(date + tail <= end).only_enforce_if(literal)
                model.add(date == 0).only_enforce_if(~literal)
                interval = model.new_optional_fixed_size_interval_var(date, 1, literal, "issue")
            model.add_hint(date, witness if separate_blocks or i == picked else 0)
            calendars[resource].append(interval)
            dates.append(date)
        for a, b, lag in arm.lags:
            row = model.add(dates[b] >= dates[a] + lag)
            if not separate_blocks:
                row.only_enforce_if(literal)
        if separate_blocks:
            for resource, intervals in calendars.items():
                model.add_cumulative(intervals, [1] * len(intervals), capacities[resource])
        starts.append(tuple(dates))
    model.add_hint(end, ends[picked])
    for resource, intervals in shared.items():
        model.add_cumulative(intervals, [1] * len(intervals), capacities[resource])
    return UnitAlternativeModel(model, selected, tuple(starts), end, horizon, common)
