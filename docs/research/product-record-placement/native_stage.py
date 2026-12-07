"""Reproduce normal record-provider selection and replay on a complete reduced compiler input."""

import argparse
import hashlib
import math
import sys
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace


def main():
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import ScratchBudgetExceeded, build_tick_tock_kernel_ssa
    from scripts.emission_record_choices import discover, verify
    from solver.count_bounds.record_layouts import choose, unplaced_schedule

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpsat", type=float, help="matched native deterministic budget per layout")
    parser.add_argument("--shape", nargs=3, type=int, metavar=("HEIGHT", "BATCH", "ROUNDS"), default=(6, 136, 7))
    parser.add_argument("--groups-in-flight", type=int, help="bound live greedy groups on every arm")
    parser.add_argument("--greedy-barriers", choices=("round", "none"), default="round")
    args = parser.parse_args()
    if args.cpsat is not None and (not math.isfinite(args.cpsat) or args.cpsat <= 0):
        parser.error("--cpsat must be finite and positive")
    if args.groups_in_flight is not None and args.groups_in_flight < 1:
        parser.error("--groups-in-flight must be positive")
    h, n, rounds = args.shape
    options = dict(
        forest_height=h,
        batch_size=n,
        rounds=rounds,
        execution_contract="graded",
        index_form="mirrored",
        values_only=True,
        use_greedy=True,
        greedy_priority="wavefront",
        greedy_barriers=args.greedy_barriers,
        use_git_sha=False,
        select_bit_source="path",
    )
    if args.groups_in_flight is not None:
        options["greedy_groups_in_flight"] = args.groups_in_flight
    rows = None  # Use the normal compiler input and its default access selection.
    ctx = SimpleNamespace(forest_height=h, n_groups=n // 8, rounds=rounds)
    with TemporaryDirectory() as d:
        out = Path(d) / "schedule.json"

        def emit(trial):
            kwargs = args_to_build_kwargs(**(trial | {"output_json": str(out), "emission_plan": rows}))
            tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
            if stats["budget_exceeded"]:
                raise ValueError("native scratch allocation failed")
            return tape, stats

        emit(options)
        source = json.loads(out.read_text())
        problem, recipes, scope = discover(source, rows=rows, options=options)
        if problem is None:
            recipes = {"native": {"packet_records": []}}
            selection = {
                "status": "NO_MATCH",
                "objective": None,
                "objective_lower": None,
                "deterministic_time": 0.0,
                "covers": [],
            }
        else:
            selection = choose(problem)
        open_names = [name for name in recipes if any(name in cover for cover in selection["covers"])]
        arms = []
        trials = list(recipes.items())
        if args.cpsat:
            requested = ("native", "packed/mirrored", "relative/parent-cursor")
            if "signed-product/parent-cursor" in recipes:
                requested += ("signed-product/parent-cursor",)
            arms.extend({"name": name, "status": "unavailable"} for name in requested if name not in recipes)
            trials = [(name, recipes[name]) for name in requested if name in recipes]
            trials += [("open:" + name, recipes[name]) for name in open_names]
        for name, recipe in trials:
            trial = options | recipe
            if args.cpsat:
                trial.update(
                    use_greedy=False,
                    cpsat_workers=1,
                    cpsat_random_seed=0,
                    cpsat_objective="makespan",
                    cpsat_deterministic_time=args.cpsat,
                    cpsat_time_limit=240,
                    cpsat_greedy_alap_slack=15,
                    cpsat_interleave=False,
                )
            print("solving", name, file=sys.stderr, flush=True)
            graph = unplaced_schedule(options, recipe["packet_records"], out)
            counts = {
                e: sum(op["engine"] == e for op in graph["ssa_ops"]) for e in ("alu", "valu", "load", "store", "flow")
            }
            try:
                tape, stats = emit(trial)
            except ScratchBudgetExceeded as exc:
                arms.append(
                    {"name": name, "status": "scratch_budget_exceeded", "reason": str(exc), "unplaced_issues": counts}
                )
                continue
            except RuntimeError as exc:
                if not args.cpsat or "CP-SAT scheduling failed (Unknown, deterministic budget," not in str(exc):
                    raise
                arms.append({"name": name, "status": "unknown", "reason": str(exc), "unplaced_issues": counts})
                continue
            result = verify(out, source, recipe["packet_records"], tape, ctx, trial)
            extra = (
                {
                    k: v
                    for k, v in stats.items()
                    if k.startswith("cpsat") or k in ("solver_status", "solver_bound", "solver_objective", "lb_cycles")
                }
                if args.cpsat
                else {}
            )
            arms.append(
                {
                    "name": name,
                    "unplaced_issues": counts,
                    "issues": {
                        e: sum(len(b.get(e, ())) for b in tape) for e in ("alu", "valu", "load", "store", "flow")
                    },
                    **extra,
                    "cycles": result["cycles"],
                    "sha256": hashlib.sha256(
                        json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest(),
                    "samples": result["samples"],
                }
            )
        print(
            json.dumps(
                {
                    "shape": [h, n, rounds],
                    **({"greedy_barriers": args.greedy_barriers} if args.greedy_barriers != "round" else {}),
                    **({"groups_in_flight": args.groups_in_flight} if args.groups_in_flight is not None else {}),
                    "scope": scope,
                    "recipes": recipes,
                    "ranking_status": selection["status"],
                    "ranking_score": selection["objective"],
                    "ranking_bound": selection["objective_lower"],
                    "ranking_deterministic_time": selection["deterministic_time"],
                    "open_candidates": open_names,
                    "programs": arms,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
