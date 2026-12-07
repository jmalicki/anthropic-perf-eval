"""Decide the full native 882-cycle question with and without the joint service price."""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from global_service import build
from optimizer import linear
from priced_service import strengthen
from scripts.research.cpsat_proto_ops import to_solver_model


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def solve_arm(model, arm, horizon, budget, out, expected_source):
    model = cp_model_pb2.CpModelProto.FromString(model.SerializeToString(deterministic=True))
    require(
        model.HasField("objective") and not model.objective.domain and not model.HasField("floating_point_objective"),
        "cannot drop a restricting objective",
    )
    (goal,) = model.objective.vars
    model.ClearField("objective")
    # Retain the same original 883-cycle hint as a repair seed in both arms.
    linear(model, "matched_makespan_decision", [(goal, 1)], horizon, horizon)
    actual = to_solver_model(model)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.log_search_progress = True
    solver.parameters.log_to_stdout = False
    with (out / f"{arm}.log").open("x", buffering=1) as log:
        solver.log_callback = log.write
        status = solver.solve(actual)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    stats = {
        "arm": arm,
        "status": solver.status_name(status),
        "model_sha256": digest(model),
        "constraints": len(model.constraints),
        "deterministic_budget": budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        values = list(response.solution)
        source = cp_model_pb2.CpModelProto.FromString(expected_source)
        require(len(values) == len(source.variables) and values[goal] == horizon, "incomplete or incorrect witness")
        stats["shifted"] = values[next(i for i, var in enumerate(source.variables) if var.name == "total_shifted_ops")]
        # Native replay uses exactly the original source bytes and all coordinates.
        # Fixed-source CP-SAT verification adds an independent complete check here.
        source.ClearField("solution_hint")
        source.solution_hint.vars.extend(range(len(values)))
        source.solution_hint.values.extend(values)
        checker = cp_model.CpSolver()
        checker.parameters.num_workers = 1
        checker.parameters.fix_variables_to_their_hinted_value = True
        checker.parameters.max_deterministic_time = 2
        verification = checker.solve(to_solver_model(source))
        stats["fixed_source_check"] = checker.status_name(verification)
        stats["fixed_source_check_deterministic_time"] = checker.response_proto.deterministic_time
        require(verification == cp_model.OPTIMAL, "complete witness failed source check")
        with (out / f"{arm}.solution.json").open("x") as witness:
            json.dump(values, witness)
    print(json.dumps(stats), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("certificate", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--budget", type=float, default=32)
    args = p.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected a finite positive deterministic budget")
    raw = read_model(args.source)
    archived = json.loads(args.certificate.read_bytes())
    baseline, _ = build(raw, 2)
    baseline_bytes = baseline.SerializeToString(deterministic=True)
    candidate, certificate, _, _ = strengthen(raw, baseline_bytes, 8)
    for key in ("source_sha256", "parent_sha256", "candidate_sha256", "rounded_rhs"):
        require(certificate[key] == archived[key], f"priced certificate differs in {key}")
    reconstructed = cp_model_pb2.CpModelProto.FromString(candidate.SerializeToString(deterministic=True))
    del reconstructed.constraints[-1]
    require(reconstructed.SerializeToString(deterministic=True) == baseline_bytes, "candidate changed baseline")
    args.out.mkdir()
    with (args.out / "model.pb").open("xb") as exported:
        exported.write(raw)
    print(
        json.dumps(
            {
                "makespan": 882,
                "ortools": ortools.__version__,
                "seed": 0,
                "workers": 1,
                "hint_policy": "retain identical complete original hint",
                "source_sha256": sha256(raw).hexdigest(),
                "unconditioned_baseline_sha256": digest(baseline),
                "unconditioned_candidate_sha256": digest(candidate),
                "row": "9M-S-K>=7019",
            }
        ),
        flush=True,
    )
    solve_arm(baseline, "baseline", 882, args.budget, args.out, raw)
    solve_arm(candidate, "priced", 882, args.budget, args.out, raw)


if __name__ == "__main__":
    main()
