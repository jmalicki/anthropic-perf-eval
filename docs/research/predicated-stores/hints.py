"""Generate valid forward/backward list-scheduling hints on fixed engine assignments."""

from collections import defaultdict
import heapq


def serial(engines, edges, ranks, capacities):
    successors = [[] for _ in engines]
    pending = [len(parents) for parents in edges]
    earliest = [0] * len(engines)
    for child, parents in enumerate(edges):
        for parent, lag in parents.items():
            successors[parent].append((child, lag))
    ready = [(-ranks[i], i) for i, remaining in enumerate(pending) if remaining == 0]
    heapq.heapify(ready)
    occupied = {e: defaultdict(int) for e in capacities}
    dates = [-1] * len(engines)
    while ready:
        _, task = heapq.heappop(ready)
        tick = earliest[task]
        engine = engines[task]
        while occupied[engine][tick] >= capacities[engine]:
            tick += 1
        occupied[engine][tick] += 1
        dates[task] = tick
        for child, lag in successors[task]:
            pending[child] -= 1
            earliest[child] = max(earliest[child], tick + lag)
            if pending[child] == 0:
                heapq.heappush(ready, (-ranks[child], child))
    if -1 in dates:
        raise ValueError("expected an acyclic dependence graph")
    return dates


def port_hints(program, capacities, base, releases, tails):
    engines = [op.engine for op in program.ops]
    forward = [op.pred for op in program.ops]
    reverse = [{} for _ in engines]
    for child, parents in enumerate(forward):
        for parent, lag in parents.items():
            reverse[parent][child] = lag
    best = base
    for backward, edges, priorities in (
        (False, forward, (tails, [-t for t in releases])),
        (True, reverse, (releases, [-t for t in tails])),
    ):
        for priority in priorities:
            for load_bonus in (0, 32):
                rank = [p + (load_bonus if e == "load" else 0) for e, p in zip(engines, priority, strict=True)]
                dates = serial(engines, edges, rank, capacities)
                if backward:
                    last = max(dates)
                    dates = [last - t for t in dates]
                for _ in range(2):
                    late = serial(engines, reverse, dates, capacities)
                    dates = serial(engines, forward, late, capacities)
                if max(dates) < max(best):
                    best = dates
    return best
