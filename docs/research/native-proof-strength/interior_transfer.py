"""Measure the interior service implied by a matching of mandatory native issues."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import heapq
import json
from pathlib import Path

from ortools.graph.python import max_flow
from ortools.sat import cp_model_pb2

from endpoint import objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list


def matching(edges, n):
    flow = max_flow.SimpleMaxFlow()
    for pred in sorted({p for p, _, _ in edges}):
        flow.add_arc_with_capacity(n, pred, 1)
    pairs = [flow.add_arc_with_capacity(p, q, 1) for p, q, _ in edges]
    for succ in sorted({q for _, q, _ in edges}):
        flow.add_arc_with_capacity(succ, n + 1, 1)
    require(flow.solve(n, n + 1) == flow.OPTIMAL, "max-flow failed")
    return [edge for arc, edge in zip(pairs, edges, strict=True) if flow.flow(arc)]


def calendar(clocks, releases, deadlines, capacity, horizon, priority=()):
    starts = {}
    pending = []
    ready = iter(sorted((releases[q], q) for q in clocks))
    item = next(ready, None)
    for t in range(horizon):
        while item is not None and item[0] <= t:
            q = item[1]
            heapq.heappush(pending, (q not in priority, deadlines[q], q))
            item = next(ready, None)
        for _ in range(min(capacity, len(pending))):
            _, _, q = heapq.heappop(pending)
            starts[q] = t
    return starts


def service_ceiling(clocks, releases, capacity, before):
    """Jobs released before r can all fit; later jobs have capacity*(before-r) slots."""
    histogram = Counter(releases[q] for q in clocks)
    best = len(clocks)
    earlier = 0
    for release, count in sorted(histogram.items()):
        best = min(best, earlier + capacity * max(0, before - release))
        earlier += count
    return best


def source_matching(raw, horizon, producer, consumer):
    require(producer != consumer and horizon > 0, "expected distinct engines and positive horizon")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    n = len(source.variables)
    objective_cap(source, horizon)
    _, _, hull, ordinary, _, conditional = tighten(source)
    tasks = task_list(source)
    mandatory = {q: r for r, q, lit in tasks if lit is None}
    require(len(mandatory) == sum(lit is None for _, _, lit in tasks), "shared mandatory clock")
    # One edge per pair. Use only original unconditional difference implications.
    edges = sorted(
        (p, q, 1)
        for q, r in mandatory.items()
        if r == consumer
        for p in {p for p, lag in ordinary.get(q, ()) if lag >= 1 and mandatory.get(p) == producer}
    )
    pairs = matching(edges, n)
    require(bool(pairs), "no positive-lag mandatory matching")
    return source, hull, conditional, tasks, edges, pairs


def extract(raw, horizon, producer, consumer, boundary):
    require(0 < boundary < horizon, "expected an interior boundary")
    source, hull, conditional, tasks, edges, pairs = source_matching(raw, horizon, producer, consumer)
    n = len(source.variables)
    preds = {p for p, _, _ in pairs}
    succs = {q for _, q, _ in pairs}
    hints = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    selected = {q: (r, lit) for r, q, lit in tasks if lit is None or hints[max(lit, ~lit)] == int(lit >= 0)}
    require(
        len(selected) == sum(lit is None or hints[max(lit, ~lit)] == int(lit >= 0) for r, q, lit in tasks),
        "shared active clock",
    )
    for q, (_, lit) in selected.items():
        require(q in hints and (lit is None or hints[max(lit, ~lit)] in (0, 1)), "missing source hint")
    releases = {q: max(hull[q], conditional.get(lit, {}).get(q, hull[q])) for q, (_, lit) in selected.items()}
    deadlines = {
        q: min(-hull[n + q], -conditional.get(lit, {}).get(n + q, hull[n + q])) for q, (_, lit) in selected.items()
    }
    rows = {engine: {q for q, (r, _) in selected.items() if r == engine} for engine in CAPACITY}

    # This earliest service counts only the selected mandatory producer group.
    # Deleting competing tasks enlarges service, hence gives an upper bound.
    cap = service_ceiling(preds, releases, CAPACITY[producer], boundary - 1)

    def construct(linked):
        starts = {}
        ready = dict(releases)
        for engine in [producer, consumer, *[r for r in CAPACITY if r not in (producer, consumer)]]:
            if engine == consumer and linked:
                for p, q, lag in edges:
                    ready[q] = max(ready[q], starts[p] + lag)
            priority = succs if engine == consumer and not linked else ()
            starts.update(calendar(rows[engine], ready, deadlines, CAPACITY[engine], horizon, priority))
        complete = len(starts) == len(selected)
        violations = sum(not releases[q] <= t <= deadlines[q] for q, t in starts.items())
        for engine, clocks in rows.items():
            usage = Counter(starts[q] for q in clocks if q in starts)
            require(max(usage.values(), default=0) <= CAPACITY[engine], "resource overload")
        return {
            "scheduled": len(starts),
            "all_scheduled": complete,
            "window_violations": violations,
            "direct_transfer_violations": sum(
                starts[p] + lag > starts[q] for p, q, lag in edges if p in starts and q in starts
            ),
            "matched_consumers_before_boundary": sum(starts[q] < boundary for q in succs if q in starts),
            "starts_sha256": sha256(json.dumps(sorted(starts.items()), separators=(",", ":")).encode()).hexdigest(),
        }

    return {
        "source_sha256": sha256(raw).hexdigest(),
        "horizon": horizon,
        "boundary_exclusive": boundary,
        "producer": producer,
        "consumer": consumer,
        "edges": len(edges),
        "matched": len(pairs),
        "active_issues": len(selected),
        "resource_counts": {r: len(v) for r, v in rows.items()},
        "max_consumers_before_boundary": cap,
        "independent": construct(False),
        "transfers": construct(True),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--boundary", type=int)
    parser.add_argument("--producer", default="cumul_load", choices=CAPACITY)
    parser.add_argument("--consumer", default="cumul_alu", choices=CAPACITY)
    args = parser.parse_args()
    print(
        json.dumps(
            extract(
                read_model(args.source),
                args.horizon,
                args.producer,
                args.consumer,
                args.boundary if args.boundary is not None else args.horizon // 2,
            ),
            indent=2,
        )
    )
