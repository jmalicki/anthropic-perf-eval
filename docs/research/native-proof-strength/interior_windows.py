"""Compare rank-based predecessor and successor bounds on the same native issue clocks."""

import argparse
from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import read_model, require, tighten
from global_service import relative_bounds
from prefix import CAPACITY, task_list


def positive_paths(jobs, graph):
    # Bit i represents the distinct resource interval at jobs[i]. The second
    # set requires at least one strictly positive lag anywhere on the path.
    reachable = {q: 1 << i for i, q in enumerate(jobs)}
    strict = defaultdict(int)
    pending = deque(jobs)
    queued = set(jobs)
    while pending:
        q = pending.popleft()
        queued.remove(q)
        for target, lag in graph.get(q, ()):
            old = reachable.get(target, 0)
            known = strict[target]
            new = old | reachable[q]
            stronger = known | (reachable[q] if lag > 0 else strict[q])
            if new == old and stronger == known:
                continue
            reachable[target] = new
            strict[target] = stronger
            if target not in queued:
                pending.append(target)
                queued.add(target)
    return strict


def bound_side(jobs, engine, graph, source, output):
    grouped = defaultdict(int)
    for index, q in enumerate(jobs):
        grouped[source[q]] |= 1 << index
    thresholds = []
    mask = 0
    for value, group in sorted(grouped.items(), reverse=True):
        mask |= group
        thresholds.append((value, mask))
    capacity = CAPACITY[engine]
    strict = positive_paths(jobs, graph)
    for q in output:
        ancestors = strict[q]
        if ancestors:
            proposed = (
                value + (count - 1) // capacity + 1
                for value, mask in thresholds
                if (count := (ancestors & mask).bit_count())
            )
            output[q] = max(output[q], max(proposed))


def report(raw, horizon):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    objective = model.objective
    require(
        len(objective.vars) == 1
        and list(objective.coeffs) == [1]
        and objective.scaling_factor == 1
        and objective.offset == 0,
        "expected a single positive makespan objective",
    )
    goal = objective.vars[0]
    require(model.variables[goal].name == "makespan", "expected makespan clock")
    n = len(model.variables)
    hints = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    add_choice_lags(model, {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]})
    _, _, absolute, ordinary, _, _ = tighten(model)
    high, relative, _, _, _ = relative_bounds(model, goal)
    tasks = task_list(model)
    mandatory = {q: r for r, q, lit in tasks if lit is None}
    require(len(mandatory) == sum(lit is None for _, _, lit in tasks), "expected distinct mandatory issue clocks")
    forward, backward = defaultdict(list), defaultdict(list)
    for q, terms in ordinary.items():
        if q >= n:
            continue
        for p, lag in terms:
            if p < n and lag >= 0 and p != q:
                forward[p].append((q, lag))
                backward[q].append((p, lag))
    head = {q: absolute[q] for q in mandatory}
    tail = {q: high + relative[n + q] for q in mandatory}
    original_head, original_tail = dict(head), dict(tail)
    for engine in CAPACITY:
        group = sorted(q for q, resource in mandatory.items() if resource == engine)
        bound_side(group, engine, forward, original_head, head)
        bound_side(group, engine, backward, original_tail, tail)
    require(all(head[q] <= hints[q] <= hints[goal] - tail[q] for q in mandatory), "bound excludes verified hint")

    def row(q):
        return {
            "clock": model.variables[q].name,
            "index": q,
            "native_witness_tick": hints[q],
            "old": [original_head[q], horizon - original_tail[q]],
            "new": [head[q], horizon - tail[q]],
        }

    ranked = sorted(mandatory, key=lambda q: (horizon - head[q] - tail[q], q))
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "reported_horizon": horizon,
        "hint_horizon": hints[goal],
        "mandatory_issues": len(mandatory),
        "head_improvements": sum(head[q] > original_head[q] for q in mandatory),
        "tail_improvements": sum(tail[q] > original_tail[q] for q in mandatory),
        "improvements_on_both_sides": sum(head[q] > original_head[q] and tail[q] > original_tail[q] for q in mandatory),
        "narrowest_windows": [row(q) for q in ranked[:5]],
        "largest_tail_gains": [row(q) for q in sorted(mandatory, key=lambda q: (original_tail[q] - tail[q], q))[:5]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(report(read_model(args.source), args.horizon), indent=2))
