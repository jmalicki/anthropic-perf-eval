"""Find scratch reuse changes that release work from a scoped issue window."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from heapq import heappop, heappush, nsmallest
from itertools import chain, combinations, groupby

from problem import SCRATCH_SIZE
from scripts.kernel_lift import scratch_edges
from scripts.research.constant_issue_repair import checked_ops, lift_source
from scripts.research.constant_issue_search import CAPACITY, CalendarProblem
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.shadow_scratch import check_edges, ordered_layout_for_clocks


def required_edges(source, layout):
    """Retain true dependencies and reuse order forced by contiguous operands."""
    scratch, raw = scratch_edges(source.ops)
    edges = {edge: scratch[edge] for edge in raw}
    for edge, lag in source.memory.items():
        edges[edge] = max(lag, edges.get(edge, 0))

    active = list(range(SCRATCH_SIZE))
    readers = defaultdict(set)
    writers = []
    for _, bundle in groupby(source.ops, key=lambda op: op.cycle):
        pending = {}
        for op in bundle:
            for word in op.reads:
                readers[active[word]].add(op.index)
            for word in op.writes:
                version = SCRATCH_SIZE + len(writers)
                if layout.words[version] != word:
                    raise ValueError("scratch layout and writer order differ")
                writers.append(op.index)
                pending[word] = version
        for word, version in pending.items():
            active[word] = version

    versions = defaultdict(list)
    for version, offset in layout.offsets.items():
        versions[layout.root(version), offset].append(version)
    for sharing in versions.values():
        for prior, later in zip(sharing, sharing[1:]):
            writer = writers[later - SCRATCH_SIZE]
            if prior >= SCRATCH_SIZE:
                edges[writers[prior - SCRATCH_SIZE], writer] = 1
            for reader in readers[prior] - {writer}:
                edges.setdefault((reader, writer), 0)
    return edges


def scoped_windows(graph, seed, anchor, horizon, radius, cutoffs=()):
    """Propagate the same boundary, radius, and explicitly requested cutoffs."""
    problem = CalendarProblem.from_graph(graph)
    floors, ceilings = [0] * graph.n, [horizon - 1] * graph.n
    for row in cutoffs:
        if type(row["at_or_before"]) is not bool or type(row["tick"]) is not int:
            raise ValueError("expected a Boolean direction and integer tick for each cutoff")
        for issue in row["operations"]:
            if type(issue) is not int or not 0 <= issue < graph.n:
                raise ValueError("cutoff issue is outside the source tape")
            if row["at_or_before"]:
                ceilings[issue] = min(ceilings[issue], row["tick"])
            else:
                floors[issue] = max(floors[issue], row["tick"] + 1)
    ticks = [seed[members[0]] for members in problem.groups.members]
    starts = [
        max(floors[i], anchor, tick - radius) if tick >= anchor else max(floors[i], tick) for i, tick in enumerate(seed)
    ]
    stops = [
        min(ceilings[i], tick + radius) if tick >= anchor else min(ceilings[i], tick) for i, tick in enumerate(seed)
    ]
    low = [max(starts[i] for i in members) for members in problem.groups.members]
    high = [min(stops[i] for i in members) for members in problem.groups.members]
    problem.bounds(low, high)
    if any(lo > hi for lo, hi in zip(low, high, strict=True)):
        raise ValueError("empty issue interval in the requested scope")
    return problem, ticks, low, high


def mandatory_work(problem, low, high, start, stop, resource):
    return sum(
        demand[resource]
        for demand, first, last in zip(problem.demand, low, high, strict=True)
        if start <= first and last < stop
    )


def _delay(problem, ticks, high, group, stop):
    adjusted = list(ticks)
    pending = [(stop, group)]
    while pending:
        tick, node = heappop(pending)
        if tick <= adjusted[node]:
            continue
        if tick > high[node]:
            return None
        adjusted[node] = tick
        for after, lag in problem.groups.succs[node]:
            heappush(pending, (tick + lag, after))
    return [adjusted[g] for g in problem.groups.group]


def release_window(kernel, seed, *, anchor, stop, horizon, radius, resource="lanes", cutoffs=(), candidates=12):
    """Find a proposed clock vector for the checked paired scratch allocator."""
    if not 0 <= anchor < stop < horizon or radius < 0 or candidates < 1 or resource not in CAPACITY:
        raise ValueError("bad release window, horizon, radius, resource, or candidate count")
    code = kernel["instrs"]
    _, original = lift_source(kernel)
    if len(seed) != original.n or any(type(tick) is not int or not 0 <= tick < horizon for tick in seed):
        raise ValueError("expected one in-horizon integer time per original issue")
    check_edges(original.edges, seed)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    required = required_edges(original, layout)
    relaxed = replace(original, edges=required)
    before, original_times, original_low, original_high = scoped_windows(
        original, seed, anchor, horizon, radius, cutoffs
    )
    if any(not lo <= tick <= hi for lo, tick, hi in zip(original_low, original_times, original_high, strict=True)):
        raise ValueError("seed is outside the requested issue scope")
    logical, times, relaxed_low, relaxed_high = scoped_windows(relaxed, seed, anchor, horizon, radius, cutoffs)
    initial = mandatory_work(before, original_low, original_high, anchor, stop, resource)
    remaining = mandatory_work(logical, relaxed_low, relaxed_high, anchor, stop, resource)
    capacity = (stop - anchor) * CAPACITY[resource]

    def choices():
        for group, members in enumerate(logical.groups.members):
            original_group = before.groups.group[members[0]]
            if not (
                logical.demand[group][resource]
                and original_low[original_group] >= anchor
                and original_high[original_group] < stop <= relaxed_high[group]
            ):
                continue
            clocks = _delay(logical, times, relaxed_high, group, stop)
            if clocks is not None:
                broken = sum(clocks[a] + lag > clocks[b] for (a, b), lag in original.edges.items())
                moved = sum(a != b for a, b in zip(clocks, seed, strict=True))
                yield broken, moved, members[0], clocks

    selected = [(i, clocks) for _, _, i, clocks in nsmallest(candidates, choices(), key=lambda row: row[:3])]
    attempts = chain(
        (((i,), clocks) for i, clocks in selected),
        (((i, j), list(map(max, first, second))) for (i, first), (j, second) in combinations(selected, 2)),
    )
    best = (initial, None, (), {})
    for targets, clocks in attempts:
        if best[0] <= capacity:
            break
        try:
            allocation, stats = ordered_layout_for_clocks(layout, original.ops, clocks, SCRATCH_SIZE)
            code = layout.lower(allocation)
            ops = checked_ops(kernel | {"instrs": code})
            # A version-preserving renaming keeps the memory addresses. Re-lift
            # the selected candidate independently before accepting that premise.
            edges, _ = scratch_edges(ops)
            for edge, lag in original.memory.items():
                edges[edge] = max(lag, edges.get(edge, 0))
            check_edges(edges, clocks)
            trial = replace(original, ops=ops, edges=edges)
            problem, _, low, high = scoped_windows(trial, seed, anchor, horizon, radius, cutoffs)
        except ValueError:
            continue
        work = mandatory_work(problem, low, high, anchor, stop, resource)
        if work < best[0]:
            best = (work, clocks, targets, stats)
    return best[1], {
        "original_work": initial,
        "required_edge_work": remaining,
        "recolored_work": best[0],
        "capacity": capacity,
        "resource": resource,
        "anchor": anchor,
        "stop": stop,
        "horizon": horizon,
        "radius": radius,
        "targets": best[2],
        "selected_targets": len(selected),
        **best[3],
    }
