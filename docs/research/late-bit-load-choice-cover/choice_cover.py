from __future__ import annotations

from collections import defaultdict, deque
import gzip
import json
from runpy import run_path

HORIZON = 123


def adjacency(arcs):
    rows = defaultdict(dict)
    for u, v, lag in arcs:
        rows[u][v] = max(rows[u].get(v, lag), lag)
    return rows


def extend(base_distances, original, added):
    """Update a completed max-distance vector after adding one active branch."""
    delta = {}
    queue = deque()
    queued = set()

    def relax(u, v, lag):
        current = delta.get(u, base_distances.get(u))
        if current is None:
            return
        previous = delta.get(v, base_distances.get(v))
        bound = current + lag
        if previous is None or previous < bound:
            delta[v] = bound
            if v not in queued:
                queue.append(v)
                queued.add(v)

    for u, edges in added.items():
        for v, lag in edges.items():
            relax(u, v, lag)
    while queue:
        current = queue.popleft()
        queued.remove(current)
        for graph in (original, added):
            for v, lag in graph.get(current, {}).items():
                relax(current, v, lag)
    return {**base_distances, **delta}


def compile_cover(study, data):
    source, goal, loads, domains, ordinary_lags, fixed, implications = data
    proof_study = study / "late-bit-load-precedence"
    check = run_path(str(proof_study / "check.py"))
    raw = gzip.decompress((study / "late-bit-affine-join/open.pb.gz").read_bytes())
    source, anchors, _ = check["prove"](raw, "open", json.loads((proof_study / "load-122.json").read_text()))
    facts = check["differences"](source)
    zero = len(source.variables)
    gap = [(goal, zero, -HORIZON)]
    ordinary = facts[()] + anchors + gap
    reverse = [(v, u, lag) for u, v, lag in ordinary]
    reverse_adjacency = adjacency(reverse)
    groups = check["alternatives"](source, 7)
    case_rows = []
    for choice in groups:
        pair = []
        for literal in choice:
            known = {literal, *(~l for l in choice if l != literal)}
            # Single exactly-one choices are sufficient. Other guard groups
            # remain unconstrained, including unchosen CSE decisions.
            guard_rows = [
                edge for required, edges in facts.items() if required and set(required) <= known for edge in edges
            ]
            for active in known:
                index, value = (active, 1) if active >= 0 else (~active, 0)
                guard_rows.extend(((zero, index, value), (index, zero, -value)))
            check["close"](zero + 1, ordinary + guard_rows, zero)
            pair.append(adjacency((v, u, d) for u, v, d in guard_rows))
        case_rows.append(pair)
    promoted = dict(ordinary_lags)
    recorded = {}
    for after in loads:
        base = check["close"](zero + 1, reverse, after)
        for group, (a, b) in enumerate(case_rows):
            projected_a = extend(base, reverse_adjacency, a)
            projected_b = extend(base, reverse_adjacency, b)
            for before in loads:
                if before == after or before not in projected_a or before not in projected_b:
                    continue
                bound_a, bound_b = projected_a[before], projected_b[before]
                common = min(bound_a, bound_b)
                loose = domains[after][0] - domains[before][1]
                previous = max(loose, promoted.get((before, after), loose))
                if common > previous:
                    promoted[before, after] = common
                    recorded[before, after] = (group, bound_a, bound_b)
    label = {v.name: i for i, v in enumerate(source.variables)}
    witness_pair = (label["c623"], label["c1020"])
    selected = recorded[witness_pair]
    if promoted[witness_pair] < 23:
        raise ValueError("did not recover the verified missing guarded lag")
    summary = {
        "ordinary_pair_lags": len(ordinary_lags),
        "promoted_pair_lags": len(promoted),
        "improved_pairs": len(recorded),
        "witness_pair_cover": [*selected],
        "witness_pair_lag": promoted[witness_pair],
    }
    return (source, goal, loads, domains, promoted, fixed, implications), summary
