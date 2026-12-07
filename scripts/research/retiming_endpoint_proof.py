"""Bounded endpoint probing for mandatory, single-tick physical issue graphs.

The caller supplies one fixed arm with audited dependencies. Every operation
consumes one slot of its declared engine. Forward zero-lag arcs are supported.
Graphs with backward arcs, including cycles, are deferred to the caller.
"""

from collections import defaultdict

from scripts.kernel_lift import CAP
from scripts.research.issue_capacity_windows import _overload


def supported(graph):
    return all(op.index == i and op.engine in CAP for i, op in enumerate(graph.ops)) and all(
        0 <= u < v < graph.n and type(delay) is int and delay >= 0 for (u, v), delay in graph.edges.items()
    )


def weighted_paths(graph, *, max_relaxations=250_000):
    if len(graph.edges) > max_relaxations or not supported(graph):
        return None
    incoming = defaultdict(dict)
    outgoing = defaultdict(dict)
    relaxations = 0
    for (u, v), delay in sorted(graph.edges.items()):
        relaxations += 1 + len(incoming[u])
        if relaxations > max_relaxations:
            return None
        outgoing[u][v] = delay
        incoming[v][u] = max(incoming[v].get(u, 0), delay)
        for a, length in incoming[u].items():
            incoming[v][a] = max(incoming[v].get(a, 0), length + delay)
    return incoming, outgoing


def prune_endpoints(
    graph, low, high, *, proof=None, max_probes=4096, max_probe_jobs=1_000_000, max_relaxations=250_000
):
    """Probe endpoints inside caller-proved issue windows.

    Returned bounds are valid even when a deterministic work limit stops the
    probe. The independent proof checker starts from the graph's full horizon
    windows, so archived proofs should start there as well.
    """
    if len(low) != graph.n or len(high) != graph.n or min(max_probes, max_probe_jobs, max_relaxations) < 0:
        raise ValueError("invalid issue windows or probe budget")
    if any(type(t) is not int or t < 0 for t in low) or any(type(t) is not int for t in high):
        raise ValueError("expected integer issue windows")
    lo, hi = list(low), list(high)
    stats = {"probes": 0, "jobs_scanned": 0, "lower_cuts": 0, "upper_cuts": 0, "rounds": 0}
    probe_limit = min(max_probes, max_probe_jobs // max(1, graph.n))
    if not supported(graph):
        return lo, hi, stats | {"stopped": "unsupported"}
    paths = weighted_paths(graph, max_relaxations=max_relaxations)
    if paths is None:
        return lo, hi, stats | {"stopped": "path_budget"}
    inbound, _ = paths
    stats["reachable_pairs"] = sum(map(len, inbound.values()))
    descendants = defaultdict(dict)
    for successor, ancestors in inbound.items():
        for ancestor, gap in ancestors.items():
            descendants[ancestor][successor] = gap
    by_engine = defaultdict(list)
    for op in graph.ops:
        by_engine[op.engine].append(op.index)
    engines = ("load", "flow", "store", "valu", "alu")

    def conflict(op, tick):
        if stats["probes"] >= probe_limit:
            return None
        stats["probes"] += 1
        left = {j: min(hi[j], tick - lag) for j, lag in inbound[op].items()}
        right = {j: max(lo[j], tick + lag) for j, lag in descendants[op].items()}
        left[op] = right[op] = tick
        for engine in engines:
            jobs = [(right.get(j, lo[j]), left.get(j, hi[j]), j) for j in by_engine[engine]]
            stats["jobs_scanned"] += len(jobs)
            for first, last, j in jobs:
                if first > last:
                    return ("empty", j)
            overload = _overload(jobs, CAP[engine])
            if overload is not None:
                return (engine, overload[0], overload[1])
        return None

    while True:
        changed = False
        stats["rounds"] += 1
        for engine in engines:
            for i in by_engine[engine]:
                while lo[i] <= hi[i] and (witness := conflict(i, lo[i])) is not None:
                    if proof is not None:
                        proof.append(("lower", i, lo[i], *witness))
                    lo[i] += 1
                    for successor, gap in descendants[i].items():
                        lo[successor] = max(lo[successor], lo[i] + gap)
                    stats["lower_cuts"] += 1
                    changed = True
                while lo[i] <= hi[i] and hi[i] > lo[i] and (witness := conflict(i, hi[i])) is not None:
                    if proof is not None:
                        proof.append(("upper", i, hi[i], *witness))
                    hi[i] -= 1
                    for ancestor, gap in inbound[i].items():
                        hi[ancestor] = min(hi[ancestor], hi[i] - gap)
                    stats["upper_cuts"] += 1
                    changed = True
                if lo[i] > hi[i]:
                    return lo, hi, stats | {"conflict": i}
                if stats["probes"] >= probe_limit:
                    return lo, hi, stats | {"stopped": "probe_budget"}
        if not changed:
            return lo, hi, stats


def verify_endpoint_proof(graph, horizon, steps, conflict):
    """Replay bound changes using direct graph edges and explicit slot counts."""
    if not supported(graph) or type(horizon) is not int or horizon < 1:
        raise ValueError("expected a forward, mandatory, single-tick issue graph and positive horizon")
    edges = sorted(graph.edges.items())

    def propagate(low, high):
        for (u, v), lag in edges:
            low[v] = max(low[v], low[u] + lag)
        for (u, v), lag in reversed(edges):
            high[u] = min(high[u], high[v] - lag)

    low, high = [0] * graph.n, [horizon - 1] * graph.n
    propagate(low, high)
    for step in steps:
        side, i, tick, engine, *witness = step
        if not 0 <= i < graph.n or side not in ("lower", "upper") or low[i] > high[i]:
            raise ValueError("invalid endpoint")
        if tick != (low[i] if side == "lower" else high[i]):
            raise ValueError("cut does not apply to the current endpoint")
        first, last = low.copy(), high.copy()
        first[i] = last[i] = tick
        propagate(first, last)
        if engine == "empty":
            (job,) = witness
            if not 0 <= job < graph.n or first[job] <= last[job]:
                raise ValueError("claimed empty interval has a possible tick")
        else:
            start, end = witness
            if engine not in CAP or not 0 <= start <= end < horizon:
                raise ValueError("invalid capacity-window claim")
            issues = sum(op.engine == engine and start <= first[op.index] <= last[op.index] <= end for op in graph.ops)
            if issues <= CAP[engine] * (end - start + 1):
                raise ValueError("claimed interval fits engine capacity")
        if side == "lower":
            low[i] += 1
        else:
            high[i] -= 1
        propagate(low, high)
    if not 0 <= conflict < graph.n or low[conflict] <= high[conflict]:
        raise ValueError("certificate has no terminal conflict")
