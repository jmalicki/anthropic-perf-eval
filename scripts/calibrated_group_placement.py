"""Place a fixed tree-access count plan with CP-SAT and measured single-site costs.

For 16 rounds, batch 256 and the pinned path-bit scheduler, measure changing one
group's encoding at a time. Fit an additive change in simulator cycles. CP-SAT
then assigns groups jointly, preserving each seed round's counts. Only measured
fixed-count proposals can replace the seed. Neither the calibration objective
nor its optima are bounds on scheduled cycles.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import multiprocessing
import os
from pathlib import Path

from scripts.emission_packet_choice import seed_packet_options
from scripts.emission_rewrite_choices import seed_rewrites
from scripts.emission_structure import add_output_arguments
from scripts.justify_on_best_sweep import ALL3, PRIO, SHAPED
from solver.emission_plan import expand_plan, load_plan, plan_document


def propose(rows, costs, distances, per_distance):
    from ortools.sat.python import cp_model

    proposals = []
    for distance in distances:
        model = cp_model.CpModel()
        chosen = {}
        changed = []
        objective = []
        for r, groups in costs.items():
            counts = Counter(rows[r])
            for g, effects in enumerate(groups):
                for enc, delta in effects.items():
                    variable = model.NewBoolVar(f"r{r}_g{g}_{enc}")
                    chosen[r, g, enc] = variable
                    objective.append(delta * variable)
                    if enc != rows[r][g]:
                        changed.append(variable)
                model.AddExactlyOne(chosen[r, g, enc] for enc in effects)
            for enc, count in counts.items():
                model.Add(sum(var for (rnd, _, kind), var in chosen.items() if rnd == r and kind == enc) == count)
        model.Add(sum(changed) == distance)
        model.Minimize(sum(objective))
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        for _ in range(per_distance):
            status = solver.Solve(model)
            if status == cp_model.INFEASIBLE:
                break
            if status != cp_model.OPTIMAL:
                raise RuntimeError(f"unexpected placement solve status {solver.StatusName(status)}")
            result = [r.copy() for r in rows]
            moves = []
            for (r, g, enc), var in chosen.items():
                if solver.Value(var) and rows[r][g] != enc:
                    result[r][g] = enc
                    moves.append(var)
            proposals.append((result, round(solver.ObjectiveValue())))
            model.Add(sum(moves) < distance)
    return proposals


def search(plan, distances, per_distance, passes, *, build_options=None, values_only=True):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts
    from kernel_build_args import build_kernel_with_args

    if build_options is None:
        build_options = SHAPED | PRIO | ALL3 | {"select_bit_source": "path"} | seed_rewrites(plan)
    build_options = {"values_only": values_only} | seed_packet_options(plan) | build_options
    rows = expand_plan(plan, 16, 32, 10)
    cache = {}

    def score(candidate):
        key = tuple(map(tuple, candidate))
        if key not in cache:
            try:
                instrs, stats = build_kernel_with_args(
                    emission_plan=candidate, output_json=os.devnull, use_git_sha=False, verbose=False, **build_options
                )
                cache[key] = (
                    None
                    if stats["budget_exceeded"]
                    else scored_cycle_counts(instrs, stats, values_only=build_options.get("values_only", True))
                )
            except scheduler_rs.ScratchBudgetExceeded:
                cache[key] = None
        return cache[key]

    seed_score = score(rows)
    if seed_score is None:
        raise ValueError("seed exceeds the scratch budget")
    best_score = seed_score
    best = seed_score["cycles"]
    trace = {"seed_cycles": best, "seed_score": seed_score, "passes": []}
    # Pip's OR-Tools and the native scheduler must be loaded in separate processes.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for _ in range(passes):
            costs = {}
            for r, row in enumerate(rows):
                encodings = sorted(set(row))
                if len(encodings) == 1:
                    continue
                costs[r] = []
                for g, original in enumerate(row):
                    effects = {original: 0}
                    for enc in encodings:
                        if enc == original:
                            continue
                        candidate = [x.copy() for x in rows]
                        candidate[r][g] = enc
                        measured_score = score(candidate)
                        if measured_score is not None:
                            effects[enc] = measured_score["cycles"] - best
                    costs[r].append(effects)
            if not costs:
                break
            proposals = pool.apply(propose, (rows, costs, distances, per_distance))
            start = rows
            records = []
            for proposal, delta in proposals:
                measured_score = score(proposal)
                measured = measured_score["cycles"] if measured_score is not None else None
                edits = [[r, g, enc] for r in costs for g, enc in enumerate(proposal[r]) if enc != start[r][g]]
                records.append(
                    {"edits": edits, "predicted_delta": delta, "simulator_cycles": measured, "score": measured_score}
                )
                if measured is not None and measured < best:
                    best, rows, best_score = measured, proposal, measured_score
            trace["passes"].append({"proposals": records, "best_cycles": best})
            if rows is start:
                break
    trace.update(builds=len(cache), best_cycles=best, best_score=best_score)
    doc = plan_document(rows, 10, build_options=build_options)
    doc.update(seed_packet_options(doc))
    return doc, trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_output_arguments(parser)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--trace", required=True, type=Path)
    parser.add_argument("--distance", type=int, nargs="+", default=[2, 3, 4])
    parser.add_argument("--per-distance", type=int, default=5)
    parser.add_argument("--passes", type=int, default=1)
    args = parser.parse_args()
    if min(args.distance) < 2 or min(args.passes, args.per_distance) < 1:
        parser.error("distances must be >= 2 and budgets >= 1")
    plan, trace = search(
        load_plan(args.seed), sorted(set(args.distance)), args.per_distance, args.passes, values_only=args.values_only
    )
    args.out.write_text(json.dumps(plan, indent=1) + "\n")
    args.trace.write_text(json.dumps(trace, indent=1) + "\n")
    print(
        f"{trace['seed_cycles']} -> {trace['best_cycles']} simulator cycles ({trace['best_score']['score_kind']}), {trace['builds']} builds"
    )


if __name__ == "__main__":
    main()
