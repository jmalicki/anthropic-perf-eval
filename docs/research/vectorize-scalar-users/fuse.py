"""Re-vectorize scalar reaching definitions of a vector operand across issue dates."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.kernel_lift import CAP, scratch_edges
from scripts.research.constant_issue_repair import checked_ops, verify_reference, read_json
from scripts.research.retiming_revectorization import reaching_octets


def coalesce(tape, limit=None):
    if limit is not None and limit < 1:
        raise ValueError("the maximum number of fusions must be positive")
    code = tape["instrs"]
    ops = checked_ops(tape)
    groups = list(reaching_octets(ops))
    times = [o.cycle for o in ops]
    edges, _ = scratch_edges(ops)
    preds, succs = defaultdict(list), defaultdict(list)
    for (a, b), lag in edges.items():
        preds[b].append((a, lag))
        succs[a].append((b, lag))
    vector = Counter(o.cycle for o in ops if o.engine == "valu")
    used = set()
    selected = []

    # Prefer groups with few legal slots. Recompute bounds when previous moves
    # shared a dependency, including anti-dependencies through reused words.
    def window(group):
        low, high = 0, len(code) - 1
        for i in group:
            for j, lag in preds[i]:
                if j in group:
                    if lag:
                        return 1, 0
                else:
                    low = max(low, times[j] + lag)
            for j, lag in succs[i]:
                if j not in group:
                    high = min(high, times[j] - lag)
        return low, high

    def openings(group):
        low, high = window(group)
        return [t for t in range(low, high + 1) if vector[t] < CAP["valu"]]

    groups.sort(key=lambda g: (len(openings(g)), g))
    for group in groups:
        if not used.isdisjoint(group):
            continue
        dates = openings(group)
        if not dates:
            continue
        tick = min(dates, key=lambda t: (vector[t], sum(abs(times[i] - t) for i in group), t))
        used.update(group)
        for i in group:
            times[i] = tick
        vector[tick] += 1
        selected.append(group)
        if limit is not None and len(selected) >= limit:
            break
    if any(times[b] < times[a] + lag for (a, b), lag in edges.items()):
        raise ValueError("coalescing violated a scratch precedence")
    heads = {g[0] for g in selected}
    out = [{} for _ in code]
    for i, op in enumerate(ops):
        if i in used and i not in heads:
            continue
        out[times[i]].setdefault("valu" if i in heads else op.engine, []).append(list(op.slot))
    result = tape | dict(instrs=[b for b in out if b])
    verify_reference(result, tape)
    return result, dict(
        candidates=len(groups),
        selected=len(selected),
        cross_tick=sum(len({ops[i].cycle for i in g}) > 1 for g in selected),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--limit", type=int)
    a = p.parse_args()
    src = read_json(a.source)
    tape = (
        src
        if isinstance(src, dict)
        else dict(instrs=src, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    )
    result, report = coalesce(tape, a.limit)
    with a.out.open("x") as f:
        json.dump(result["instrs"], f, separators=(",", ":"))
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
