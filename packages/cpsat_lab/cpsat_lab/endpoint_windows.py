"""Bounded endpoint probing for mandatory single-tick resource schedules.

The caller supplies one fixed arm with audited dependencies. Every operation
consumes one slot of its declared engine. Forward zero-lag arcs are supported.
Graphs with backward arcs, including cycles, are deferred to the caller.
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256

from .issue_bounds import _overload


def supported(graph, capacities):
    return all(op.index == i and op.engine in capacities for i, op in enumerate(graph.ops)) and all(
        0 <= u < v < graph.n and type(delay) is int and delay >= 0 for (u, v), delay in graph.edges.items()
    )


def weighted_paths(graph, capacities, *, max_relaxations=250_000):
    if type(max_relaxations) is not int or max_relaxations < 0:
        raise ValueError("expected a nonnegative integer relaxation limit")
    if len(graph.edges) > max_relaxations or not supported(graph, capacities):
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
    graph, low, high, capacities, *, proof=None, max_probes=4096, max_probe_jobs=1_000_000, max_relaxations=250_000
):
    """Probe endpoints inside caller-proved issue windows.

    Returned bounds are valid even when a deterministic work limit stops the
    probe. The independent proof checker starts from the graph's full horizon
    windows, so archived proofs should start there as well.
    """
    limits = (max_probes, max_probe_jobs, max_relaxations)
    if any(type(limit) is not int or limit < 0 for limit in limits):
        raise ValueError("expected nonnegative integer work limits")
    if len(low) != graph.n or len(high) != graph.n:
        raise ValueError("invalid issue windows")
    if any(type(t) is not int or t < 0 for t in low) or any(type(t) is not int for t in high):
        raise ValueError("expected integer issue windows")
    lo, hi = list(low), list(high)
    stats = {"probes": 0, "jobs_scanned": 0, "lower_cuts": 0, "upper_cuts": 0, "rounds": 0}
    probe_limit = min(max_probes, max_probe_jobs // max(1, graph.n))
    if not supported(graph, capacities):
        return lo, hi, stats | {"stopped": "unsupported"}
    paths = weighted_paths(graph, capacities, max_relaxations=max_relaxations)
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
    engines = tuple(capacities)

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
            overload = _overload(jobs, capacities[engine])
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


def _propagate(edges, low, high):
    for (u, v), lag in edges:
        low[v] = max(low[v], low[u] + lag)
    for (u, v), lag in reversed(edges):
        high[u] = min(high[u], high[v] - lag)


def _initial(graph, horizon):
    low, high = [0] * graph.n, [horizon - 1] * graph.n
    _propagate(sorted(graph.edges.items()), low, high)
    return low, high


def verify_endpoint_proof(graph, horizon, steps, conflict, capacities):
    """Replay bound changes using direct graph edges and explicit slot counts."""
    if not supported(graph, capacities) or type(horizon) is not int or horizon < 1:
        raise ValueError("expected a forward, mandatory, single-tick issue graph and positive horizon")
    edges = sorted(graph.edges.items())
    low, high = _initial(graph, horizon)
    last_witness = None
    for step in steps:
        if not isinstance(step, (tuple, list)) or len(step) not in (5, 6):
            raise ValueError("invalid proof step")
        side, i, tick, engine, *witness = step
        if (
            type(i) is not int
            or type(tick) is not int
            or not 0 <= i < graph.n
            or side not in ("lower", "upper")
            or low[i] > high[i]
        ):
            raise ValueError("invalid endpoint")
        if tick != (low[i] if side == "lower" else high[i]):
            raise ValueError("cut does not apply to the current endpoint")
        first, last = low.copy(), high.copy()
        first[i] = last[i] = tick
        _propagate(edges, first, last)
        last_witness = {"tested_job": i, "tested_tick": tick}
        if engine == "empty" and len(witness) == 1:
            (job,) = witness
            if type(job) is not int or not 0 <= job < graph.n or first[job] <= last[job]:
                raise ValueError("claimed empty interval has a possible tick")
            last_witness["empty_job"] = job
        else:
            if len(witness) != 2 or any(type(value) is not int for value in witness):
                raise ValueError("invalid capacity-window claim")
            start, end = witness
            if not isinstance(engine, str) or engine not in capacities or not 0 <= start <= end < horizon:
                raise ValueError("invalid capacity-window claim")
            jobs = [
                op.index
                for op in graph.ops
                if op.engine == engine and start <= first[op.index] <= last[op.index] <= end
            ]
            available = capacities[engine] * (end - start + 1)
            if len(jobs) <= available:
                raise ValueError("claimed interval fits engine capacity")
            last_witness.update(resource=engine, window=[start, end], jobs=jobs, available_slots=available)
        if side == "lower":
            low[i] += 1
        else:
            high[i] -= 1
        _propagate(edges, low, high)
    if conflict is not None and (
        type(conflict) is not int or not 0 <= conflict < graph.n or low[conflict] <= high[conflict]
    ):
        raise ValueError("certificate has no terminal conflict")
    return low, high, last_witness


@dataclass(frozen=True)
class _Job:
    index: int
    engine: str
    name: str


@dataclass(frozen=True)
class _Graph:
    ops: tuple[_Job, ...]
    edges: dict[tuple[int, int], int]

    @property
    def n(self):
        return len(self.ops)


def _declared_graph(spec):
    if not isinstance(spec, dict) or spec.keys() != {"schema_version", "horizon", "jobs", "resources", "edges"}:
        raise ValueError("expected a scheduling DAG declaration")
    if type(spec["schema_version"]) is not int or spec["schema_version"] != 1:
        raise ValueError("expected scheduling DAG schema version 1")
    horizon, capacities, jobs, dependencies = (spec[key] for key in ("horizon", "resources", "jobs", "edges"))
    if type(horizon) is not int or horizon < 1:
        raise ValueError("expected a positive integer horizon")
    if (
        not isinstance(capacities, dict)
        or not capacities
        or any(
            not isinstance(name, str) or not name or type(capacity) is not int or capacity < 1
            for name, capacity in capacities.items()
        )
    ):
        raise ValueError("expected named resources with positive integer capacities")
    if not isinstance(jobs, list) or not jobs or not isinstance(dependencies, list):
        raise ValueError("expected a nonempty job list and an edge list")
    ids = {}
    ops = []
    for i, job in enumerate(jobs):
        if not isinstance(job, dict) or job.keys() != {"name", "resource"}:
            raise ValueError("each job must declare one mandatory unit issue")
        name, resource = job["name"], job["resource"]
        if (
            not isinstance(name, str)
            or not name
            or name in ids
            or not isinstance(resource, str)
            or resource not in capacities
        ):
            raise ValueError("expected a distinct job name and a declared resource")
        ids[name] = i
        ops.append(_Job(i, resource, name))
    edges = {}
    for row in dependencies:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("expected edge [before, after, lag]")
        before, after, lag = row
        if not isinstance(before, str) or not isinstance(after, str) or before not in ids or after not in ids:
            raise ValueError("edge references an undeclared job")
        pair = ids[before], ids[after]
        if pair[0] >= pair[1] or type(lag) is not int or lag < 0 or pair in edges:
            raise ValueError("expected unique forward edges with nonnegative integer lags")
        edges[pair] = lag
    digest = sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return _Graph(tuple(ops), edges), dict(sorted(capacities.items())), horizon, digest


def diagnose_endpoint_windows(spec, **limits):
    """Probe a declared unit-issue DAG and return a digest-bound certificate."""
    graph, capacities, horizon, digest = _declared_graph(spec)
    low, high = _initial(graph, horizon)
    steps = []
    _, _, stats = prune_endpoints(graph, low, high, capacities, proof=steps, **limits)
    certificate = {"schema_version": 1, "dag_sha256": digest, "cuts": steps, "terminal_conflict": stats.get("conflict")}
    return {"work": stats, "certificate": certificate} | replay_endpoint_certificate(spec, certificate)


def replay_endpoint_certificate(spec, certificate):
    """Recompute the case, implied domains, and named resource witness."""
    graph, capacities, horizon, digest = _declared_graph(spec)
    if (
        not isinstance(certificate, dict)
        or certificate.keys() != {"schema_version", "dag_sha256", "cuts", "terminal_conflict"}
        or type(certificate["schema_version"]) is not int
        or certificate["schema_version"] != 1
        or certificate["dag_sha256"] != digest
    ):
        raise ValueError("certificate belongs to a different scheduling DAG")
    steps, conflict = certificate.get("cuts"), certificate.get("terminal_conflict")
    if not isinstance(steps, (list, tuple)):
        raise TypeError("expected a sequence of endpoint cuts")
    low, high, witness = verify_endpoint_proof(graph, horizon, steps, conflict, capacities)
    if witness is not None:
        for field in ("tested_job", "empty_job"):
            if field in witness:
                witness[field] = graph.ops[witness[field]].name
        if "jobs" in witness:
            witness["jobs"] = [graph.ops[i].name for i in witness["jobs"]]
    return {
        "status": "infeasible" if conflict is not None else "inconclusive",
        "horizon": horizon,
        "windows": {op.name: [low[i], high[i]] for i, op in enumerate(graph.ops)},
        "last_witness": witness,
        "empty_job": graph.ops[conflict].name if conflict is not None else None,
    }
