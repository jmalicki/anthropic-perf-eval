"""Scan source-checked mandatory LOAD fans, using transitive signed lags."""

import argparse
from bisect import insort
from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from endpoint import read_model, require, tighten, close_bounds
from joint_flow_order import cp_model_pb2, hint_values, makespan_objective, verify_assignment
from prefix import task_list


def ancestors(target, edges):
    distance = {target: 0}
    pending = deque([target])
    queued = {target}
    while pending:
        current = pending.popleft()
        queued.remove(current)
        for predecessor, lag in edges.get(current, ()):
            arrival = lag + distance[current]
            if predecessor in distance and distance[predecessor] >= arrival:
                continue
            distance[predecessor] = arrival
            if predecessor not in queued:
                pending.append(predecessor)
                queued.add(predecessor)
    return distance


def analyze(raw, *, clocks=(), budget=1, replay_raw=None, root_horizon=None, export=None, solve_root=False):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(model)
    verify_assignment(model, hint)
    goal = makespan_objective(model)
    horizon = hint[goal]
    replay = json.loads(replay_raw) if replay_raw is not None else None
    if replay is not None:
        verify_assignment(model, replay)
    n = len(model.variables)
    _, _, _, ordinary, _, _ = tighten(model)
    tails = ancestors(goal, ordinary)
    fans = defaultdict(list)
    mandatory_loads = []
    issue_clocks = set()
    for engine, clock, guard in task_list(model):
        issue_clocks.add(clock)
        if engine == "cumul_load" and guard is None:
            mandatory_loads.append(clock)
            tail = tails.get(clock, -1)
            if tail < 0:
                continue
            for pred, lag in ancestors(clock, ordinary).items():
                if pred < n and lag >= 0 and pred != clock and pred != goal:
                    require(hint[clock] - hint[pred] >= lag, "source hint violates forward path")
                    fans[pred].append((lag, tail, clock))

    require(len(set(mandatory_loads)) == len(mandatory_loads), "duplicate mandatory LOAD clock")
    model.variables[goal].domain[:] = [horizon, horizon]
    _, _, original, ordinary, guarded, _ = tighten(model)
    strengthened = original.copy()
    records = []
    cut_lags = {}
    for clock, fan in fans.items():
        if len(fan) <= 2:
            continue
        fan.sort(reverse=True)
        best = (horizon + original[n + clock], 0, 0, ())
        dates = []
        cursor = 0
        while cursor < len(fan):
            delay = fan[cursor][0]
            while cursor < len(fan) and fan[cursor][0] == delay:
                _, tail, job = fan[cursor]
                insort(dates, (-tail, job))
                cursor += 1
            # An even-sized fan cannot beat its odd prefix on capacity two.
            for i in range(2, len(dates), 2):
                tail = -dates[i][0]
                total = tail + delay + i // 2
                if total > best[0]:
                    best = (total, tail, delay, tuple(job for _, job in dates[: i + 1]))
        lag, tail, delay, jobs = best
        if not jobs:
            continue
        require(len(set(jobs)) == len(jobs), "duplicate mandatory LOAD")
        require(horizon - hint[clock] >= lag, "original witness violates LOAD fan deadline")
        if replay is not None:
            require(replay[goal] - replay[clock] >= lag, "archived replay violates LOAD fan deadline")
        cut_lags[clock] = lag
        strengthened[n + clock] = lag - horizon
        records.append(
            {
                "clock": model.variables[clock].name,
                "index": clock,
                "native_issue": clock in issue_clocks,
                "original_earliest": original[clock],
                "witness_start": hint[clock],
                "original_latest": -original[n + clock],
                "tightened_latest": horizon - lag,
                "gain": lag - horizon - original[n + clock],
                "tail": tail,
                "delay": delay,
                "successors": len(jobs),
                "example_jobs": [model.variables[j].name for j in jobs[:12]],
            }
        )
    complements = {
        target: [(arms[l], arms[~l]) for l in arms if l >= 0 and ~l in arms] for target, arms in guarded.items()
    }
    closed = close_bounds(strengthened, ordinary, complements)
    for i, val in enumerate(hint):
        require(closed[i] <= val <= -closed[n + i], "strengthened closure excludes original witness")
    summary = {
        "source_sha256": sha256(raw).hexdigest(),
        "horizon": horizon,
        "mandatory_loads": len(mandatory_loads),
        "tail_proven_loads": sum(clock in tails and tails[clock] >= 0 for clock in mandatory_loads),
        "all_ancestor_fans": len(fans),
        "fans_over_capacity": sum(len(rows) > 2 for rows in fans.values()),
        "directly_improved_clocks": len(records),
        "directly_improved_native_issues": sum(row["native_issue"] for row in records),
        "improved_upper_bounds_after_closure": sum(c > o for c, o in zip(closed[n:], original[n:], strict=True)),
        "improved_issue_upper_bounds_after_closure": sum(closed[n + c] > original[n + c] for c in issue_clocks),
        "example_lags": sorted(
            (r for r in records if r["native_issue"] and r["clock"] != "c404"), key=lambda r: (-r["gain"], r["index"])
        )[:5],
    }
    if replay is not None:
        summary["replay"] = {"assignment_sha256": sha256(replay_raw).hexdigest(), "makespan": replay[goal]}
    if clocks:
        selected = {row["clock"]: row for row in records if row["clock"] in clocks}
        require(set(selected) == set(clocks), "requested clock has no tightening")
        candidate = cp_model_pb2.CpModelProto.FromString(raw)
        for name in clocks:
            clock = selected[name]["index"]
            candidate.constraints.add(name=f"mandatory_load_fan_deadline_{name}").linear.CopyFrom(
                cp_model_pb2.LinearConstraintProto(
                    vars=[goal, clock], coeffs=[1, -1], domain=[cut_lags[clock], (1 << 63) - 1]
                )
            )
        verify_assignment(candidate, hint)
        summary["selected_cuts"] = [selected[name] for name in clocks]
        summary["candidate_sha256"] = sha256(candidate.SerializeToString()).hexdigest()
        if export:
            with export.open("xb") as output:
                output.write(candidate.SerializeToString())
        if solve_root:
            from cpsat_lab import compare_models

            limits = {"fix": {"makespan": horizon}} if root_horizon is None else {"upper": {"makespan": root_horizon}}
            comparison = compare_models(
                raw, candidate, **limits, stage="root", project=clocks, deterministic_budget=budget, retain_domains=True
            )
            summary["root_pair"] = {"comparison": comparison.report, "domains": comparison.domains}
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="+")
    parser.add_argument("--root-clock", action="append", default=[])
    parser.add_argument("--root-horizon", type=int)
    parser.add_argument("--export-only", type=Path)
    parser.add_argument("--budget", type=float, default=1)
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    if (args.replay or args.export_only or args.root_clock) and len(args.source) != 1:
        parser.error("replay, export, or root probe requires a single source")
    if (args.export_only or args.root_horizon is not None) and not args.root_clock:
        parser.error("export or root horizon requires at least one --root-clock")
    replay = read_model(args.replay) if args.replay else None
    for path in args.source:
        answer = analyze(
            read_model(path),
            clocks=args.root_clock,
            budget=args.budget,
            replay_raw=replay,
            root_horizon=args.root_horizon,
            export=args.export_only,
            solve_root=bool(args.root_clock and not args.export_only),
        )
        print(json.dumps({"path": str(path), **answer}), flush=True)


if __name__ == "__main__":
    main()
