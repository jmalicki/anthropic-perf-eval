"""Run the historical native whole-shift controls or replay their exported models."""

import argparse
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

ARMS = ("split", "literal", "project")


def run_native(root: Path) -> None:
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples
    from solver.emission_plan import expand_plan
    from verification.kernel_dataflow import check

    plan = json.loads(Path("docs/studies/stage1-graded-884-plan.json").read_text())
    options = plan["build_options"] | {
        "rounds": 16,
        "use_greedy": False,
        "batch_size": 256,
        "greedy_split_shift": False,
        "cpsat_split_shift_hint": False,
        "enable_eliminate_vbroadcast": False,
        "cpsat_greedy_bounds": "policy-only",
        "cpsat_greedy_alap_slack": "none",
        "cpsat_symmetry_rows": "none",
        "cpsat_objective": "makespan",
        "cpsat_makespan_rows": "none",
        "cpsat_time_limit": 300,
        "cpsat_deterministic_time": 2.0,
        "cpsat_workers": 1,
        "cpsat_compact_precedence": False,
        "transform": plan["build_options"]["transform"] + ["late-pure-cse"],
        "address_forms": {f"r3.g{i}": v for i, v in enumerate(plan["incumbent"]["address_encoding"])},
    }
    for arm in ARMS:
        dest = root / arm
        dest.mkdir(parents=True, exist_ok=True)
        os.environ.pop("APE_EXPERIMENT_SYNC_SHIFT", None)
        if arm != "split":
            os.environ["APE_EXPERIMENT_SYNC_SHIFT"] = arm
        os.environ["APE_SHIFT_EXPERIMENT_TRACE"] = "1"
        model = dest / "model.pb"
        model.unlink(missing_ok=True)
        os.environ["CPSAT_EXPORT_MODEL"] = str(model)
        os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(dest / "error.ssa.json")
        print("BEGIN", arm, flush=True)
        ssa = dest / "schedule.ssa.json"
        instructions, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10),
            verbose=False,
            output_json=str(ssa),
            **options,
        )
        tape = dict(instrs=instructions, forest_height=10, batch_size=256, rounds=16, values_only=True)
        row = simulate_samples(tape)
        row["proof"] = check({"instrs": instructions}, json.loads(ssa.read_text())).ok
        counts = Counter()
        for bundle in instructions:
            counts.update({engine: len(slots) for engine, slots in bundle.items()})
        row["issue_counts"] = dict(counts)
        row["scratch"] = stats["peak_live"]
        row["model_sha256"] = hashlib.sha256(model.read_bytes()).hexdigest()
        row["tape_sha256"] = hashlib.sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest()
        save_kernel_to_json(instructions, str(dest / "native.kernel.json"), 10, 256, 16, 123, values_only=True)
        (dest / "result.json").write_text(json.dumps(row, indent=2) + "\n")
        print(arm, row, flush=True)


def first_response(root: Path) -> None:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    for arm in ARMS:
        dest = root / arm
        source = dest / "model.pb"
        model = cp_model.CpModel()
        if not model.proto.parse_text_format(str(cp_model_pb2.CpModelProto.FromString(source.read_bytes()))):
            raise ValueError(f"Could not load {source}")
        solver = cp_model.CpSolver()
        params = solver.parameters
        params.num_workers = 1
        params.interleave_search = True
        params.linearization_level = 2
        params.cp_model_probing_level = 2
        params.randomize_search = True
        params.max_deterministic_time = 2.0
        params.max_time_in_seconds = 300.0
        params.stop_after_first_solution = True
        status = solver.status_name(solver.solve(model))
        response = solver.response_proto
        feasible = status in ("FEASIBLE", "OPTIMAL")
        if feasible:
            stop = "first solution"
        elif response.wall_time >= params.max_time_in_seconds:
            stop = "wall backstop"
        elif response.deterministic_time >= params.max_deterministic_time:
            stop = "deterministic budget"
        else:
            stop = status
        row = dict(
            status=status,
            dtime=response.deterministic_time,
            wall_time=response.wall_time,
            objective=solver.objective_value if feasible else None,
            bound=solver.best_objective_bound,
            branches=solver.num_branches,
            conflicts=solver.num_conflicts,
            stop=stop,
        )
        (dest / "first.json").write_text(json.dumps(row, indent=2) + "\n")
        print(arm, row, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("run", choices=("native", "first"))
    args = parser.parse_args()
    if args.run == "native":
        run_native(args.output.resolve())
    else:
        first_response(args.output.resolve())
