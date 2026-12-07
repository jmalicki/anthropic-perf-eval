"""Replay model identities or rerun the matched unrestricted parity experiment."""

import argparse
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(ROOT / "packages/cpsat_lab"), str(ROOT)]

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
import ortools
from endpoint import read_model, require
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import verify_assignment

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
BUILDER = "c87161c4f6cdce62ccc2a60fffd179cbe3491acc0a3ee34db940922bf986189c"
BUDGET = 64


def snapshots():
    raw = read_model(HERE / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE, "unexpected source model")
    builder_path = HERE / "producer_parity.py"
    code = builder_path.read_bytes()
    require(sha256(code).hexdigest() == BUILDER, "unexpected parity builder")
    module = types.ModuleType("parity_builder_snapshot")
    module.__file__ = str(builder_path)
    exec(compile(code, str(builder_path), "exec"), module.__dict__)
    original = cp_model_pb2.CpModelProto.FromString(raw)
    models, _, _, _ = module.build(raw)
    require(len(models) == 2, "expected two arms")
    original_hint = dict(zip(original.solution_hint.vars, original.solution_hint.values, strict=True))
    for model in models:
        require(model.objective == original.objective, "original objective changed")
        require(
            list(model.variables[: len(original.variables)]) == list(original.variables), "original domains changed"
        )
        hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
        require(all(hint.get(i) == value for i, value in original_hint.items()), "original hint changed")
        goal = next(i for i, v in enumerate(model.variables) if v.name == "makespan")
        require(hint[goal] == 883, "expected 883 hint")
    return raw, [m.SerializeToString(deterministic=True) for m in models]


def check():
    _, data = snapshots()
    for name, model in zip(("baseline", "lifted"), data, strict=True):
        receipt = json.loads((HERE / f"parity-optimization-{name}.json").read_bytes())
        require(receipt["source_sha256"] == SOURCE and receipt["parity_script_sha256"] == BUILDER, "source mismatch")
        require(receipt["model_sha256"] == sha256(model).hexdigest() and receipt["arm"] == name, "model mismatch")
        require(receipt["budget"] == BUDGET and receipt["status"] == "FEASIBLE", "unexpected archived result")
        require(receipt["incumbent"] == 883 and receipt["best_objective_bound"] == 882, "unexpected archived bounds")
        print(name, receipt["model_sha256"], receipt["deterministic_time"], flush=True)


def run(directory):
    require(ortools.__version__ == "9.15.6755", "expected OR-Tools 9.15.6755")
    raw, snapshots_data = snapshots()
    original = cp_model_pb2.CpModelProto.FromString(raw)
    directory.mkdir(parents=False, exist_ok=False)
    for name, data in zip(("baseline", "lifted"), snapshots_data, strict=True):
        model = cp_model_pb2.CpModelProto.FromString(data)
        solver = cp_model.CpSolver()
        p = solver.parameters
        p.num_workers = 1
        p.random_seed = 0
        p.linearization_level = 2
        p.max_deterministic_time = BUDGET
        p.absolute_gap_limit = 0
        p.relative_gap_limit = 0
        p.mip_compute_true_objective_bound = True
        bounds = []

        def on_bound(value):
            if math.isfinite(value) and (not bounds or value != bounds[-1]):
                bounds.append(value)

        solver.best_bound_callback = on_bound
        status = solver.solve(to_solver_model(model))
        r = solver.response_proto
        require(status != cp_model.MODEL_INVALID, r.solution_info)
        valid = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        result = {
            "ortools_version": ortools.__version__,
            "source_sha256": SOURCE,
            "parity_script_sha256": BUILDER,
            "model_sha256": sha256(data).hexdigest(),
            "arm": name,
            "parameters": str(p),
            "budget": BUDGET,
            "status": solver.status_name(status),
            "incumbent": r.objective_value if valid else None,
            "best_objective_bound": r.best_objective_bound if valid else (bounds[-1] if bounds else None),
            "bound_callback_values": bounds,
            "deterministic_time": r.deterministic_time,
            "deterministic_budget_overshoot": max(0, r.deterministic_time - BUDGET),
            "branches": r.num_branches,
            "conflicts": r.num_conflicts,
            "binary_propagations": r.num_binary_propagations,
            "integer_propagations": r.num_integer_propagations,
            "lp_iterations": r.num_lp_iterations,
            "restarts": r.num_restarts,
        }
        if valid and r.objective_value < 883:
            values = list(r.solution)
            verify_assignment(model, values)
            verify_assignment(original, values[: len(original.variables)])
            contender = {
                "source_sha256": SOURCE,
                "model_sha256": result["model_sha256"],
                "makespan": r.objective_value,
                "values": values[: len(original.variables)],
            }
            with (directory / f"{name}-contender.json.gz").open("xb") as f:
                f.write(gzip.compress(json.dumps(contender, separators=(",", ":")).encode(), mtime=0))
            result["contender_file"] = f"{name}-contender.json.gz"
            result["original_and_augmented_assignment_verified"] = True
        with (directory / f"{name}.json").open("x") as f:
            json.dump(result, f, indent=2, allow_nan=False)
            f.write("\n")
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="rebuild and check archived model identities without solving"
    )
    mode.add_argument("--run-dir", type=Path, help="fresh output directory for both 64-unit solves")
    args = parser.parse_args()
    if args.check:
        check()
    else:
        run(args.run_dir)


if __name__ == "__main__":
    main()
