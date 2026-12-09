"""Resource and precedence lower bounds for fixed instruction sets in topological order."""

from collections import defaultdict
from heapq import heappop, heappush


def _release_bounds(nodes, engines, capacities):
    """Prove earliest releases using each ancestor's mandatory issue and path lag."""
    ancestors = []
    release = []
    for i, (pred, eng) in enumerate(zip(nodes, engines, strict=True)):
        lag = {i: 0}
        bound = 0
        for j, edge in pred.items():
            bound = max(bound, release[j] + edge)
            for k, dist in ancestors[j].items():
                lag[k] = max(lag.get(k, 0), dist + edge)
        ancestors.append(lag)
        jobs = defaultdict(list)
        for j, offset in lag.items():
            if engines[j] in capacities:
                jobs[engines[j]].append((release[j] if j < i else bound, offset))
        for e, tasks in jobs.items():
            for b in {offset for _, offset in tasks}:
                starts = sorted((r for r, lag in tasks if lag >= b), reverse=True)
                for n, start in enumerate(starts, 1):
                    # n jobs must issue in inclusive [start, date(i)-b].
                    bound = max(bound, start + b - 1 + (n + capacities[e] - 1) // capacities[e])
        release.append(bound)
    return release


def issue_windows(predecessors, engines, capacities):
    """Return per-op earliest dates, required trailing ticks, and a makespan floor."""
    n = len(predecessors)
    lo = _release_bounds([*predecessors, {i: 1 for i in range(n)}], [*engines, None], capacities)
    reverse = [{} for _ in range(n)]
    for i, pred in enumerate(predecessors):
        for j, lag in pred.items():
            reverse[n - j - 1][n - i - 1] = lag
    tails = _release_bounds(reverse, list(reversed(engines)), capacities)[::-1]
    return lo[:-1], tails, lo[-1]


def _overload(jobs, capacity):
    """Each (earliest, latest, reference) job needs one slot at an integer tick."""
    if not jobs:
        return None
    if capacity < 0:
        raise ValueError("capacity must be nonnegative")
    if capacity == 0:
        first, last, ref = jobs[0]
        return first, last, [ref]
    jobs = sorted(jobs)
    available = []
    i = 0
    tick = jobs[0][0]
    while i < len(jobs) or available:
        if not available:
            tick = max(tick, jobs[i][0])
        while i < len(jobs) and jobs[i][0] <= tick:
            heappush(available, jobs[i][1])
            i += 1
        deadline = available[0]
        if deadline < tick:
            # Earliest-deadline scheduling has missed this deadline. Recover
            # the actual demand certificate from the input domains.
            due = sorted((job for job in jobs if job[1] <= deadline), reverse=True)
            for count, (release, _, _) in enumerate(due, start=1):
                if count > capacity * (deadline - release + 1):
                    members = sorted(j[2] for j in due if j[0] >= release)
                    return release, deadline, members
            raise AssertionError("missed deadline without a capacity-window witness")
        for _ in range(min(capacity, len(available))):
            heappop(available)
        tick += 1
    return None
