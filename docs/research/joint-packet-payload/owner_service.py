"""Shared guarded work with source-proved LOAD/FLOW and STORE endpoint owners."""

import argparse
from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat.python import cp_model

from service import CAPACITY, WEIGHT, _arcs, _solver, prepare, read_model


def paths(arcs, *, reverse):
    """Use nonnegative clock lags with at most one conditional edge."""
    ordinary = defaultdict(set)
    conditional = defaultdict(set)
    for guards, edges in arcs.items():
        if len(guards) > 1:
            continue
        for before, after, lag in edges:
            if lag >= 0 and before != after:
                src, dst = (after, before) if reverse else (before, after)
                if not guards:
                    ordinary[src].add((dst, lag))
                else:
                    conditional[src].add((dst, lag, next(iter(guards))))
    return ordinary, conditional


def downstream(ordinary, start, limit):
    result = {start: 0}
    queue = deque(result)
    while queue:
        p = queue.popleft()
        for q, lag in ordinary.get(p, ()):
            d = min(limit, result[p] + lag)
            if d > result.get(q, -1):
                result[q] = d
                queue.append(q)
    return result


def owner_links(tasks, intervals, horizon, width, arcs, reverse):
    if not width:
        return {}, {}, [(1, 0)] * len(tasks)
    gate_engines = {"cumul_store"} if reverse else {"cumul_load", "cumul_flow"}
    ordinary, guarded = paths(arcs, reverse=reverse)
    if reverse:
        intervals = [(horizon - 1 - high, horizon - 1 - low) for low, high in intervals]
    gates = {}
    candidates = defaultdict(set)
    for i, ((engine, clock, guard), (a, b)) in enumerate(zip(tasks, intervals, strict=True)):
        if a >= width or b < 0:
            continue
        if engine in gate_engines and guard is None:
            gates[i] = (clock, engine, max(0, a), min(width - 1, b))
        if engine in WEIGHT:
            candidates[clock].add((i, guard))
    links = defaultdict(dict)
    for owner, (clock, _, _, _) in gates.items():
        fixed = downstream(ordinary, clock, width)
        for c in fixed.keys() & candidates.keys():
            if fixed[c] >= 1:
                for issue, _ in candidates[c]:
                    links[issue][owner] = fixed[c]
        for src, delay in fixed.items():
            for dst, lag, guard in guarded.get(src, ()):
                if delay + lag >= 1:
                    for issue, active in candidates.get(dst, ()):
                        if guard == active:
                            needed = min(width, delay + lag)
                            links[issue][owner] = max(links[issue].get(owner, -1), needed)
    gates = {i: data for i, data in gates.items() if any(i in p for p in links.values())}
    return gates, links, intervals


def add_window(model, guards, tasks, intervals, horizon, width, arcs, reverse):
    """Any actual endpoint arithmetic must fit its associated gate service."""
    gates, links, windows = owner_links(tasks, intervals, horizon, width, arcs, reverse)
    owner_events = {}
    gate_bins = defaultdict(list)
    for i, (_, engine, begin, end) in sorted(gates.items()):
        owner_events[i] = {}
        for tick in range(begin, end + 1):
            enabled = model.new_bool_var(f"owner_{i}_{tick}_{reverse}")
            owner_events[i][tick] = enabled
            gate_bins[engine, tick].append(enabled)
        model.add_at_most_one(owner_events[i].values())
    for (engine, _), row in gate_bins.items():
        model.add(sum(row) <= CAPACITY[engine])
    work = []
    bins = defaultdict(list)
    selected = {}
    for i, ((engine, _, bit), (begin, end)) in enumerate(zip(tasks, windows, strict=True)):
        if engine not in WEIGHT:
            continue
        selected[i] = []
        for tick in range(max(0, begin), min(width, end + 1)):
            implications = [
                [flag for when, flag in owner_events[owner].items() if when <= tick - lag]
                for owner, lag in sorted(links.get(i, {}).items())
            ]
            if any(not group for group in implications):
                continue
            hit = model.new_bool_var(f"issue_{i}_{tick}_{reverse}")
            if bit is not None:
                model.add_implication(hit, guards(bit))
            for group in implications:
                model.add_bool_or([~hit, *group])
            bins[engine, tick].append(hit)
            selected[i].append(hit)
            work.append(WEIGHT[engine] * hit)
        if len(selected[i]) > 1:
            model.add_at_most_one(selected[i])
    for (engine, _), row in bins.items():
        model.add(sum(row) <= CAPACITY[engine])
    return (
        sum(work),
        selected,
        {"owners": len(gates), "owned_issues": len(links), "paths": sum(map(len, links.values()))},
    )


def analyze(raw, horizon, launch, drain, budget, *, arm=None):
    if min(launch, drain) < 0 or launch + drain >= horizon:
        raise ValueError("invalid endpoint interval")
    source, model, _, lit, work, tasks, _, intervals = prepare(raw, horizon)
    (choice,) = [r for r in source.constraints if r.name.startswith("alt_one_")]
    if arm is not None:
        model.add(lit(choice.exactly_one.literals[arm]) == 1)
    base = _solver(budget)
    model.minimize(work)
    status = base.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError(f"work census not proved: {base.status_name(status)}")
    total = int(base.objective_value)
    model.add(work >= total)
    arcs = _arcs(source)
    head, heads, head_info = add_window(model, lit, tasks, intervals, horizon, launch, arcs, False)
    tail, tails, tail_info = add_window(model, lit, tasks, intervals, horizon, drain, arcs, True)
    for i in heads.keys() & tails.keys():
        if heads[i] and tails[i]:
            model.add_at_most_one([*heads[i], *tails[i]])
    model.add(head <= 60 * launch)
    model.add(tail <= 60 * drain)
    model.minimize(work - head - tail)
    solve = _solver(budget)
    solve.parameters.cp_model_probing_level = 0
    solve.parameters.symmetry_level = 0
    status = solve.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solve.response_proto.solution_info)
    lower = max(total - 60 * (launch + drain), int(solve.best_objective_bound))
    cap = 60 * (horizon - launch - drain)
    return dict(
        source_sha256=sha256(raw).hexdigest(),
        horizon=horizon,
        head=launch,
        tail=drain,
        arm=arm,
        total_work=total,
        middle_lower=lower,
        middle_capacity=cap,
        excludes=status == cp_model.INFEASIBLE or lower > cap,
        head_projection=head_info,
        tail_projection=tail_info,
        status=solve.status_name(status),
        deterministic_budget=budget,
        deterministic_time=solve.response_proto.deterministic_time,
        projection_witness=(
            dict(
                head=solve.value(head),
                tail=solve.value(tail),
                work=solve.value(work),
                selected=next(i for i, g in enumerate(choice.exactly_one.literals) if solve.boolean_value(lit(g))),
            )
            if status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
            else None
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--head", type=int, required=True)
    parser.add_argument("--tail", type=int, required=True)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--arm", choices=range(3), type=int)
    args = parser.parse_args()
    print(
        json.dumps(
            analyze(read_model(args.source), args.horizon, args.head, args.tail, args.budget, arm=args.arm), indent=2
        )
    )
