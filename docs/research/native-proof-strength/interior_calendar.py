"""Replay the five issue resources and direct selected precedence edges at original clock IDs."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from joint_flow import hint_values
from prefix import CAPACITY, task_list


def replay(raw, fixture, horizon):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    n = len(model.variables)
    hint = hint_values(model)
    goal = objective_cap(model, horizon)
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    _, _, hull, unguarded, guarded, _ = tighten(model)
    fixed = defaultdict(set, {q: set(terms) for q, terms in unguarded.items()})
    for q, arms in guarded.items():
        for lit, terms in arms.items():
            if hint[max(lit, ~lit)] == int(lit >= 0):
                fixed[q].update(terms)
    for i in booleans:
        hull[i], hull[n + i] = hint[i], -hint[i]
    close_bounds(hull, fixed, {})
    tasks = [(r, q) for r, q, g in task_list(model) if g is None or hint[max(g, ~g)] == int(g >= 0)]
    engines = {q: r for r, q in tasks}
    require(len(engines) == len(tasks), "multiple active intervals share a clock")
    data = json.loads(fixture)
    require(
        isinstance(data, list)
        and all(isinstance(row, list) and len(row) == 2 and all(type(v) is int for v in row) for row in data),
        "invalid original clock dates",
    )
    starts = dict(data)
    require(len(data) == len(starts) and starts.keys() == engines.keys(), "incorrect active clock set")
    require(all(0 <= t < horizon and hull[q] <= t <= -hull[n + q] for q, t in starts.items()), "bad date")
    usage = Counter((engines[q], date) for q, date in starts.items())
    require(all(count <= CAPACITY[r] for (r, _), count in usage.items()), "issue capacity exceeded")
    direct = [(p, q, d) for q in starts for p, d in fixed[q] if p in starts]
    positive = [(p, q, d) for p, q, d in direct if d > 0]
    require(all(starts[p] + d <= starts[q] for p, q, d in positive), "positive direct lag failed")
    bad_direct = Counter(d for p, q, d in direct if starts[p] + d > starts[q])
    indirect = [
        (p, z, q, d, e)
        for q in starts
        for z, e in fixed[q]
        if z < n and z not in starts
        for p, d in fixed[z]
        if p in starts and starts[p] + d + e > starts[q]
    ]
    # Find a concrete two-row lift failure using the original, unguarded two-clock rows.
    candidates = {(p, z, q, d, e) for p, z, q, d, e in indirect if d >= 0 and e >= 0}
    needed = {(p, z, d) for p, z, q, d, e in candidates} | {(z, q, e) for p, z, q, d, e in candidates}
    supports = {}
    original = cp_model_pb2.CpModelProto.FromString(raw)
    for index, row in enumerate(original.constraints):
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        linear = row.linear
        if len(linear.vars) != 2 or sorted(linear.coeffs) != [-1, 1] or not linear.domain:
            continue
        (p, _), (q, _) = sorted(zip(linear.vars, linear.coeffs, strict=True), key=lambda pair: pair[1])
        for key in ((p, q, linear.domain[0]), (q, p, -linear.domain[-1])):
            if key in needed:
                supports.setdefault(key, (index, row.name))
    p, z, q, d, e = min(
        (p, z, q, d, e) for p, z, q, d, e in candidates if (p, z, d) in supports and (z, q, e) in supports
    )
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "fixture_sha256": sha256(fixture).hexdigest(),
        "horizon": horizon,
        "source_hint_makespan": hint[goal],
        "active_issues": len(starts),
        "engine_counts": dict(Counter(engines.values())),
        "peak": {r: max(f for (s, _), f in usage.items() if s == r) for r in CAPACITY},
        "direct_positive_edges": len(positive),
        "failed_positive_edges": 0,
        "failed_direct_by_lag": dict(sorted(bad_direct.items())),
        "failed_two_edge_paths": len(indirect),
        "original_path": {
            "source": [p, model.variables[p].name, starts[p]],
            "intermediate": [z, model.variables[z].name],
            "target": [q, model.variables[q].name, starts[q]],
            "lags": [d, e],
            "source_rows": [supports[p, z, d], supports[z, q, e]],
        },
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("fixture", type=Path)
    ap.add_argument("--horizon", required=True, type=int)
    args = ap.parse_args()
    print(json.dumps(replay(read_model(args.source), read_model(args.fixture), args.horizon), indent=2))
