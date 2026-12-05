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
    from scheduler_rs import build_tick_tock_kernel_ssa
    from scripts.emission_record_choices import discover, verify
    from solver.count_bounds.record_layouts import choose

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpsat", type=float, help="matched native deterministic budget per layout")
    args = parser.parse_args()
    if args.cpsat is not None and (not math.isfinite(args.cpsat) or args.cpsat <= 0):
        parser.error("--cpsat must be finite and positive")
    h, n, rounds = 6, 136, 7
    options = dict(
        forest_height=h,
        batch_size=n,
        rounds=rounds,
        execution_contract="graded",
        index_form="mirrored",
        values_only=True,
        use_greedy=True,
        greedy_priority="wavefront",
        use_git_sha=False,
        select_bit_source="path",
    )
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
        selection = choose(problem)
        open_names = [name for name in recipes if any(name in cover for cover in selection["covers"])]
        arms = []
        trials = list(recipes.items())
        if args.cpsat:
            trials = [(name, recipes[name]) for name in ("native", "packed/mirrored", "relative/parent-cursor")]
            trials += [("open:" + name, recipes[name]) for name in open_names]
        for name, recipe in trials:
            trial = options | recipe
            if args.cpsat:
                trial.update(
                    use_greedy=False,
                    cpsat_workers=1,
                    cpsat_objective="makespan",
                    cpsat_deterministic_time=args.cpsat,
                    cpsat_interleave=False,
                )
            print("solving", name, file=sys.stderr, flush=True)
            tape, stats = emit(trial)
            result = verify(out, source, recipe["packet_records"], tape, ctx, trial)
            extra = (
                {
                    k: v
                    for k, v in stats.items()
                    if k.startswith("cpsat") or k in ("solver_status", "solver_bound", "solver_objective")
                }
                if args.cpsat
                else {}
            )
            arms.append(
                {
                    "name": name,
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
