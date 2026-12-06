"""Derive an all-horizon clock deadline from competing mandatory successors."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import read_model, require
from global_service import relative_bounds
from optimizer import MAX, linear
from prefix import CAPACITY, task_list


def build(raw):
    original = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    n = len(model.variables)
    obj = model.objective
    require(
        len(obj.vars) == 1 and list(obj.coeffs) == [1] and obj.scaling_factor == 1 and obj.offset == 0,
        "expected a positive makespan objective",
    )
    goal = obj.vars[0]
    require(model.variables[goal].name == "makespan", "expected makespan clock")
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    high, bounds, ordinary, _, _ = relative_bounds(model, goal)
    tasks = task_list(model)
    mandatory = {q: r for r, q, g in tasks if g is None}
    require(len(mandatory) == sum(g is None for _, _, g in tasks), "mandatory clocks must be distinct")
    records = []
    for q in sorted(mandatory):
        by_engine = defaultdict(set)
        for other, lag in ordinary.get(n + q, ()):
            if other >= n and other - n in mandatory and lag >= 1:
                by_engine[mandatory[other - n]].add(other)
        for engine, children in by_engine.items():
            capacity = CAPACITY[engine]
            if len(children) <= capacity:
                continue
            dates = sorted(bounds[x] for x in children)
            best, index = max((date + (len(dates) - i - 1) // capacity + 1, i) for i, date in enumerate(dates))
            previous = bounds[n + q]
            if best > previous:
                records.append(
                    (
                        best - previous,
                        q,
                        engine,
                        high + best,
                        high + previous,
                        len(children),
                        len(dates) - index,
                        high + dates[index],
                    )
                )
    require(bool(records), "no later-than-head deadline improvement")
    gain, q, resource, lag, previous_lag, children, critical, child_lag = max(records)
    require(q != goal, "expected a distinct issue and makespan")
    hints = dict(zip(original.solution_hint.vars, original.solution_hint.values, strict=True))
    require(hints[goal] - hints[q] >= lag, "source hint violates derived deadline")
    linear(original, "interior_mandatory_successors", [(goal, 1), (q, -1)], lag, MAX)
    return original, {
        "source_sha256": sha256(raw).hexdigest(),
        "clock": model.variables[q].name,
        "clock_index": q,
        "successor_resource": resource,
        "capacity": CAPACITY[resource],
        "successor_count": children,
        "critical_count": critical,
        "critical_deadline_le_M_minus": child_lag,
        "before_lag": previous_lag,
        "after_lag": lag,
        "gained_ticks": gain,
        "candidate_target_engine_groups": len(records),
        "new_rows": 1,
        "new_variables": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int)
    parser.add_argument("--budget", type=float)
    args = parser.parse_args()
    if (args.budget is None) != (args.horizon is None) or (
        args.budget is not None and (not math.isfinite(args.budget) or args.budget <= 0)
    ):
        parser.error("comparison requires a positive finite budget and a horizon")
    raw = read_model(args.source)
    candidate, summary = build(raw)
    print(json.dumps(summary), flush=True)
    if args.budget is not None:
        from cpsat_lab import compare_models

        comparison = compare_models(
            raw,
            candidate,
            upper={"makespan": args.horizon},
            stage="root",
            project=summary["clock"],
            deterministic_budget=args.budget,
            retain_domains=True,
        )
        print(json.dumps({"comparison": comparison.report, "domains": comparison.domains}), flush=True)
