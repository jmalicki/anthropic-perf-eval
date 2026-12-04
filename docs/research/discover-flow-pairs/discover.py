#!/usr/bin/env python3
"""Discover capacity-one FLOW pair certificates from native protobuf rows."""

import argparse
from collections import defaultdict, deque
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

MAX = (1 << 63) - 1


def discover(p):
    if (
        p.assumptions
        or p.objective.offset != 0
        or p.objective.scaling_factor != 1
        or list(p.objective.coeffs) != [1]
        or len(p.objective.vars) != 1
    ):
        raise ValueError("requires a single positive makespan objective without assumptions")
    target = p.objective.vars[0]
    if p.variables[target].name != "makespan":
        raise ValueError("objective is not named makespan")
    flows = [
        (i, c.cumulative)
        for i, c in enumerate(p.constraints)
        if c.name == "cumul_flow" and c.HasField("cumulative") and not c.enforcement_literal
    ]
    if len(flows) != 1:
        raise ValueError("expected one unconditional FLOW cumulative")
    fi, flow = flows[0]
    if flow.capacity.vars or flow.capacity.coeffs or flow.capacity.offset != 1:
        raise ValueError("FLOW capacity is not constant one")
    intervals = defaultdict(list)
    for index, demand in zip(flow.intervals, flow.demands, strict=True):
        c = p.constraints[index]
        if not c.HasField("interval") or len(c.enforcement_literal) != 1:
            continue
        x = c.interval
        if (
            len(x.start.vars) != 1
            or list(x.start.coeffs) != [1]
            or x.start.offset
            or x.size.vars
            or x.size.coeffs
            or x.size.offset != 1
            or list(x.end.vars) != list(x.start.vars)
            or list(x.end.coeffs) != [1]
            or x.end.offset != 1
            or demand.vars
            or demand.coeffs
            or demand.offset != 1
        ):
            continue
        guard = c.enforcement_literal[0]
        if guard >= 0:
            continue
        choice = ~guard
        if list(p.variables[choice].domain) != [0, 1]:
            continue
        intervals[(x.start.vars[0], choice)].append(index)
    # Only use exact unconditional equalities binding an edge-specific mode to the
    # selector controlling that source clock's complementary FLOW presence.
    equal = defaultdict(set)
    equality_row = {}
    edges = []
    ternary = []
    for i, c in enumerate(p.constraints):
        if c.enforcement_literal or not c.HasField("linear"):
            continue
        r = c.linear
        if len(r.domain) != 2 or len(r.vars) != len(r.coeffs) or len(set(r.vars)) != len(r.vars):
            continue
        t = dict(zip(r.vars, r.coeffs, strict=True))
        if len(t) == 2 and sorted(t.values()) == [-1, 1]:
            src = next(v for v, k in t.items() if k == -1)
            dst = next(v for v, k in t.items() if k == 1)
            if list(r.domain) == [0, 0]:
                equal[src].add(dst)
                equal[dst].add(src)
                equality_row[(src, dst)] = i
                equality_row[(dst, src)] = i
            if r.domain[1] == MAX and 0 <= r.domain[0] < (1 << 31):
                edges.append((src, dst, r.domain[0], i))
        elif len(t) == 3 and sorted(t.values()) == [-1, -1, 1] and r.domain[1] == MAX and 0 <= r.domain[0] < (1 << 31):
            ternary.append((i, t, r.domain[0]))
    mode_edges = []
    for i, terms, lag in ternary:
        dst = next(v for v, k in terms.items() if k == 1)
        for mode in (v for v, k in terms.items() if k == -1):
            if list(p.variables[mode].domain) != [0, 1]:
                continue
            src = next(v for v, k in terms.items() if k == -1 and v != mode)
            for selector in equal[mode] | {mode}:
                if len(intervals[(src, selector)]) == 1:
                    mode_edges.append(
                        (
                            src,
                            dst,
                            lag,
                            selector,
                            i,
                            mode,
                            intervals[(src, selector)][0],
                            equality_row.get((mode, selector)),
                        )
                    )
                    edges.append((src, dst, lag, i))  # mode >= 0
    # Longest unconditional lower-bound paths toward makespan, with cycle detection.
    incoming = defaultdict(list)
    for src, dst, lag, index in edges:
        incoming[dst].append((src, lag, index))
    dist = {target: 0}
    path = {}
    queue = deque([target])
    queued = {target}
    depth = defaultdict(int)
    while queue:
        dst = queue.popleft()
        queued.remove(dst)
        for src, lag, index in incoming[dst]:
            d = dist[dst] + lag
            if d > dist.get(src, -(1 << 63)):
                dist[src] = d
                path[src] = (dst, index)
                depth[src] = depth[dst] + 1
                if depth[src] > len(p.variables):
                    raise ValueError("positive difference cycle")
                if src not in queued:
                    queue.append(src)
                    queued.add(src)

    def trace(src):
        out, seen = [], set()
        while src != target:
            if src in seen or src not in path:
                raise ValueError("invalid selected path")
            seen.add(src)
            dst, row = path[src]
            out.append(row)
            src = dst
        return out

    ordinary = max((v.domain[0] + dist[i] for i, v in enumerate(p.variables) if i in dist and v.domain), default=None)
    following = defaultdict(list)
    for e in mode_edges:
        following[e[0]].append(e)
    groups = defaultdict(list)
    for first in mode_edges:
        for second in following[first[1]]:
            a, b, end = first[0], first[1], second[1]
            if len({a, b, end}) < 3 or first[3] == second[3] or end not in dist:
                continue
            release = min(p.variables[a].domain[0], p.variables[b].domain[0])
            key = (release, first[2], second[2], dist[end])
            groups[key].append((first, second))
    best = None
    for (release, lag1, lag2, tail), pairs in sorted(groups.items()):
        # Greedy disjoint selection is conservative, never claims optimal discovery.
        used = set()
        selected = []
        for first, second in sorted(pairs):
            clocks, modes = {first[0], second[0]}, {first[3], second[3]}
            if clocks & used or modes & used:
                continue
            used.update(clocks | modes)
            selected.append((first, second))
        n = len(selected)
        if n == 0:
            continue
        w = lag2 + tail
        k = lag1 + w
        numerator = n * (release + k) + 2 * n + (release + w - 1)
        bound = (numerator + n) // (n + 1)
        item = {
            "bound": bound,
            "pairs": n,
            "release": release,
            "first_lag": lag1,
            "second_lag": lag2,
            "tail": tail,
            "numerator": numerator,
            "denominator": n + 1,
            "flow_cumulative_row": fi,
            "members": [
                {
                    "clocks": [p.variables[first[0]].name, p.variables[second[0]].name],
                    "selectors": [p.variables[first[3]].name, p.variables[second[3]].name],
                    "mode_rows": [first[4], second[4]],
                    "mode_channel_rows": [first[7], second[7]],
                    "interval_rows": [first[6], second[6]],
                    "tail_rows": trace(second[1]),
                }
                for first, second in selected
            ],
        }
        if best is None or (bound, n) > (best["bound"], best["pairs"]):
            best = item
    return {"ordinary_longest_path_bound": ordinary, "candidate_mode_edges": len(mode_edges), "best": best}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    args = ap.parse_args()
    raw = args.model.read_bytes()
    if args.model.suffix == ".gz":
        raw = gzip.decompress(raw)
    p = cp_model_pb2.CpModelProto.FromString(raw)
    print(json.dumps({"source_sha256": hashlib.sha256(raw).hexdigest(), **discover(p)}, indent=2))


if __name__ == "__main__":
    main()
