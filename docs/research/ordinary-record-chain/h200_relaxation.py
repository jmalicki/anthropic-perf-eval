"""Check matching support, resource lags and the threshold LP on the fixed 201 tape."""

import argparse
from collections import defaultdict
from itertools import product
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from ortools.glop import parameters_pb2
from ortools.graph.python import max_flow
from ortools.linear_solver import pywraplp

from hall_encoding import solve
from open_fixed_layout import physical_graph
from order_encoding import replay_dates
from problem import SLOT_LIMITS
from scripts.kernel_lift import condense
from verify_endpoint_windows import check


RECORD_TAPE = "f9015324cd63b2588f3cabfde64d8aacb8ad2e5cb977cea0459abbaa3f1b44f9"
HORIZON = 200


def bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def support(masks, cap, horizon):
    n = len(masks)
    if not n:
        return []
    dates, jobs = [], []
    for i, mask in enumerate(masks):
        opts = list(bits(mask))
        dates.extend(opts)
        jobs.extend([i + horizon] * len(opts))
    source = n + horizon
    flow = max_flow.SimpleMaxFlow()
    arcs = flow.add_arcs_with_capacity(jobs, dates, np.ones(len(jobs), dtype=np.int64))
    flow.add_arcs_with_capacity(np.full(n, source), np.arange(horizon, source), np.ones(n, dtype=np.int64))
    flow.add_arcs_with_capacity(np.arange(horizon), np.full(horizon, source + 1), np.full(horizon, cap))
    assert flow.solve(source, source + 1) == flow.OPTIMAL
    if flow.optimal_flow() != n:
        return None
    matching = np.flatnonzero(flow.flows(arcs))
    assert [jobs[e] - horizon for e in matching] == list(range(n))
    assigned = [dates[e] for e in matching]
    reach = [1 << t for t in range(horizon)]
    used = [0] * horizon
    for mask, t in zip(masks, assigned, strict=True):
        reach[t] |= mask
        used[t] += 1
    for via in range(horizon):
        bit = 1 << via
        onward = reach[via]
        for date, reachable in enumerate(reach):
            if reachable & bit:
                reach[date] |= onward
    free = sum(1 << t for t, count in enumerate(used) if count < cap)
    free_reachable = sum(1 << t for t, reachable in enumerate(reach) if reachable & free)
    reverse = [0] * horizon
    for t, reachable in enumerate(reach):
        if reachable & free:
            continue
        for dest in bits(reachable):
            reverse[dest] |= 1 << t
    return [mask & (free_reachable | reverse[t]) for t, mask in zip(assigned, masks, strict=True)]


def check_small():
    for cap in [1, 2]:
        for masks in product(range(1, 8), repeat=3):
            expected = [0] * len(masks)
            for dates in product(*(list(bits(mask)) for mask in masks)):
                if max(dates.count(t) for t in range(3)) <= cap:
                    for i, t in enumerate(dates):
                        expected[i] |= 1 << t
            assert support(masks, cap, 3) == (expected if any(expected) else None)
    return 2 * 7**3


def matching_windows(data):
    edges = sorted(data["edges"])
    rank = {i: k for k, i in enumerate(data["order"])}
    assert all(rank[a] < rank[b] for a, b, _ in edges)
    edges.sort(key=lambda e: (rank[e[0]], rank[e[1]]))
    ports = defaultdict(list)
    for i, p in enumerate(data["ports"]):
        ports[p].append(i)

    def propagate(horizon, dom):
        while True:
            before = dom.copy()
            for a, b, lag in edges:
                if not dom[a]:
                    return None
                lo = (dom[a] & -dom[a]).bit_length() - 1 + lag
                dom[b] &= ~((1 << lo) - 1)
            for a, b, lag in reversed(edges):
                hi = dom[b].bit_length() - 1 - lag
                dom[a] &= (1 << max(0, hi + 1)) - 1
            if not all(dom):
                return None
            for p, ids in ports.items():
                kept = support([dom[i] for i in ids], data["caps"][p], horizon)
                if kept is None:
                    return None
                for i, m in zip(ids, kept, strict=True):
                    dom[i] = m
            if before == dom:
                return dom

    def count(dom):
        return sum(v.bit_count() for v in dom)

    roots = {}
    for h in (HORIZON - 1, HORIZON):
        dom = [(1 << (h - tail)) - (1 << head) for head, tail in data["windows"]]
        base = propagate(h, dom)
        roots[h] = count(base) if base is not None else None
    if base is None:
        return None, roots, []
    degree = defaultdict(int)
    for a, b, _ in edges:
        degree[a] += 1
        degree[b] += 1
    chosen = sorted(
        (i for i, m in enumerate(base) if m.bit_count() > 1), key=lambda i: (-degree[i], base[i].bit_count(), i)
    )[:16]
    splits = []
    for i in dict.fromkeys([2942, *chosen]):
        opts = list(bits(base[i]))
        t = 152 if i == 2942 else opts[(len(opts) - 1) // 2]
        cutoff = (1 << (t + 1)) - 1
        branches = []
        for branch in (cutoff, ~cutoff):
            restricted = base.copy()
            restricted[i] &= branch
            branches.append(propagate(200, restricted) if restricted[i] else None)
        if branches == [None, None]:
            splits.append({"issue": i, "threshold": t, "both_refuted": True})
            return None, roots, splits
        union = [
            (branches[0][k] if branches[0] else 0) | (branches[1][k] if branches[1] else 0) for k in range(len(base))
        ]
        splits.append(
            {
                "issue": i,
                "threshold": t,
                "surviving_branch_dates": [count(b) if b else None for b in branches],
                "unconditional_date_deletions": count(base) - count(union),
            }
        )
        base = union
    return base, roots, splits


def regional_lags(data):
    n = len(data["order"])
    windows = np.asarray(data["windows"])
    head, tail = windows.T.copy()
    parents = [[] for _ in range(n)]
    for a, b, lag in data["edges"]:
        parents[b].append((a, lag))
    distance = np.full((n, n), -32000, dtype=np.int16)
    for b in data["order"]:
        for a, lag in parents[b]:
            reachable = distance[a] >= 0
            distance[b, reachable] = np.maximum(distance[b, reachable], distance[a, reachable] + lag)
        distance[b, b] = 0
    port = np.asarray(data["ports"])
    h = HORIZON
    pairs = []
    for b in range(n):
        aa = np.flatnonzero(distance[b] >= 3)
        slack = h - 1 - tail[b] - head[aa] - distance[b, aa]
        for s, a in zip(slack, aa):
            pairs.append((int(s), int(distance[b, a]), int(a), b))
    # Cover critical pairs across different path lengths and program regions.
    pairs.sort()
    pick = set()
    for length in [4, 8, 16, 24, 32, 48, 64, 96, 128, 160]:
        seen = set()
        for slack, gap, a, b in pairs:
            if not length <= gap < length * 1.5:
                continue
            group = (a // 64, b // 64)
            if group in seen:
                continue
            seen.add(group)
            pick.add((a, b))
            if len(seen) >= 72:
                break
    best = []
    lags = []
    for a, b in sorted(pick):
        # Include endpoints: unit capacity accounts for their actual engines.
        subset = np.flatnonzero((distance[:, a] >= 0) & (distance[b] >= 0))
        raw = int(distance[b, a])
        improved = raw
        for p, c in data["caps"].items():
            ids = subset[port[subset] == p]
            if len(ids) <= c:
                continue
            aa = distance[ids, a]
            bb = distance[b, ids]
            pa, ia = np.unique(aa, return_inverse=True)
            pb, ib = np.unique(bb, return_inverse=True)
            counts = np.zeros((len(pa), len(pb)), np.int32)
            np.add.at(counts, (ia, ib), 1)
            counts = counts[::-1, ::-1].cumsum(0).cumsum(1)[::-1, ::-1]
            lag = pa[:, None] + pb[None, :] + (counts + c - 1) // c - 1
            improved = max(improved, int(lag[counts > 0].max()))
        if improved > raw:
            lags.append((a, b, improved))
            best.append((int(head[a] + improved + tail[b] + 1), improved - raw, a, b, improved))
            parents[b].append((a, improved))
    before = head.copy()
    for b in data["order"]:
        for a, lag in parents[b]:
            head[b] = max(head[b], head[a] + lag)
    return lags, {
        "eligible_pairs": len(pairs),
        "inspected_pairs": len(pick),
        "stronger_lags": len(lags),
        "largest_individual_bounds": sorted(best, reverse=True)[:5],
        "propagated_floor": int(max(head + tail + 1)),
        "raised_releases": int(sum(before < head)),
    }


def threshold_lp(g, dom, lags):
    h = HORIZON
    lp = pywraplp.Solver.CreateSolver("GLOP")
    lp.SetNumThreads(1)
    assert "max_deterministic_time" in parameters_pb2.GlopParameters.DESCRIPTOR.fields_by_name
    assert lp.SetSolverSpecificParametersAsString("max_deterministic_time: 150 use_dual_simplex: false")
    lo = [(m & -m).bit_length() - 1 for m in dom]
    hi = [m.bit_length() - 1 for m in dom]
    assert all(m == (1 << (b + 1)) - (1 << a) for m, a, b in zip(dom, lo, hi))
    prefix = [[lp.NumVar(0, 1, "") for t in range(a, b)] for a, b in zip(lo, hi)]
    caps = {}
    for p in sorted(set(g["ports"])):
        for t in range(h):
            row = lp.RowConstraint(-lp.infinity(), g["caps"][p], "")
            slack = lp.NumVar(0, lp.infinity(), "")
            lp.Objective().SetCoefficient(slack, 1)
            row.SetCoefficient(slack, -1)
            caps[p, t] = row
    for i, vs in enumerate(prefix):
        p = g["ports"][i]
        for a, b in zip(vs, vs[1:]):
            row = lp.RowConstraint(-lp.infinity(), 0, "")
            row.SetCoefficient(a, 1)
            row.SetCoefficient(b, -1)
        for t, v in enumerate(vs, lo[i]):
            caps[p, t].SetCoefficient(v, 1)
            caps[p, t + 1].SetCoefficient(v, -1)
        row = caps[p, hi[i]]
        row.SetUb(row.ub() - 1)
    edges = {(a, b): v for a, b, v in g["edges"]}
    for a, b, lag in lags:
        edges[a, b] = max(lag, edges.get((a, b), 0))
    for (a, b), lag in edges.items():
        for t in range(lo[b], min(hi[b], hi[a] + lag - 1) + 1):
            # F_b(t) - F_a(t-lag) <= 0.
            row = lp.RowConstraint(-lp.infinity(), -int(t == hi[b]), "")
            if t < hi[b]:
                row.SetCoefficient(prefix[b][t - lo[b]], 1)
            if t - lag >= lo[a]:
                row.SetCoefficient(prefix[a][t - lag - lo[a]], -1)
    lp.Objective().SetMinimization()
    status = lp.Solve()
    result = {
        "status": status,
        "variables": lp.NumVariables(),
        "rows": lp.NumConstraints(),
        "iterations": lp.iterations(),
        "deterministic_cap": 150,
    }
    if status in (lp.OPTIMAL, lp.FEASIBLE):
        result.update(
            objective=lp.Objective().Value(),
            verified=lp.VerifySolution(1e-6, False),
            fractional_thresholds=sum(1e-7 < v.solution_value() < 1 - 1e-7 for vs in prefix for v in vs),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    tape = json.loads(args.tape.read_bytes())
    graph = physical_graph(tape)
    proof, windows = check(tape, include_windows=True)
    if proof["tape"] != RECORD_TAPE:
        raise ValueError(f"unexpected fixed physical source {proof['tape']}")
    parts = condense(graph)
    order = [issue for component in parts.order for issue in parts.members[component]]
    data = {
        "windows": [windows[i] for i in range(graph.n)],
        "order": order,
        "ports": [op.engine for op in graph.ops],
        "edges": [(a, b, lag) for (a, b), lag in graph.edges.items()],
        "caps": SLOT_LIMITS,
    }

    trials = check_small()
    domains, roots, splits = matching_windows(data)
    report = {"source": proof, "matching_support_cases": trials, "root_dates": roots, "complementary_splits": splits}
    args.out.mkdir(exist_ok=False)
    if domains is not None:
        lags, regional = regional_lags(data)
        arms = {}
        for name, rows in (("original", ()), ("regional", lags)):
            edges = graph.edges.copy()
            for a, b, lag in rows:
                edges[(a, b)] = max(lag, edges.get((a, b), 0))
            dates, result = solve(SimpleNamespace(ops=graph.ops, edges=edges), domains, HORIZON, 2)
            if dates is not None:
                output = args.out / name
                output.mkdir()
                result.update(replay_dates(tape, graph, dates, HORIZON, output))
            arms[name] = result
        report.update(region=regional, exact=arms, threshold_lp=threshold_lp(data, domains, lags))
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
