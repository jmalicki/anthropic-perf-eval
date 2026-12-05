"""Compare joint and staged optimization on two unchanged native scheduling graphs."""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model
from endpoint import read_model, require
from joint_flow import hint_values, replay
from mandatory_issue_window import certify
from optimizer import MAX, linear
from optional_pair_reduced_calibration import EXPORTS, make_candidate
from prefix import task_list
from threshold_objective import makespan_index


def model_hash(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


class Incumbents(cp_model.CpSolverSolutionCallback):
    def __init__(self, target):
        super().__init__()
        self.target = target
        self.objectives = []

    def on_solution_callback(self):
        self.objectives.append(self.objective_value)
        if self.target is not None and self.objective_value == self.target:
            self.stop_search()


def optimize(model, budget, seed, target=None):
    s = cp_model.CpSolver()
    p = s.parameters
    p.num_workers = 1
    p.random_seed = seed
    p.max_deterministic_time = budget
    p.absolute_gap_limit = 0
    p.relative_gap_limit = 0
    p.mip_compute_true_objective_bound = True
    progress = Incumbents(target)
    bounds = []
    s.best_bound_callback = bounds.append
    status = s.solve(load_model(model), progress)
    response = s.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    return {
        "model_sha256": model_hash(model),
        "status": s.status_name(status),
        "budget": budget,
        "consumed": response.deterministic_time,
        "incumbent": s.objective_value if feasible else None,
        "bound": s.best_objective_bound if feasible else (bounds[-1] if bounds else None),
        "incumbent_events": progress.objectives,
        "bound_events": bounds,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
    }, list(response.solution) if feasible else []


def bounded(model, goal, floor):
    out = cp_model_pb2.CpModelProto()
    out.CopyFrom(model)
    linear(out, "mandatory_issue_window_floor", [(goal, 1)], floor, MAX)
    return out


def checked_floor_export(source, path, goal, floor):
    """Authenticate the exported delta against the independently derived floor."""
    model = cp_model_pb2.CpModelProto.FromString(read_model(path))
    require(len(model.constraints) == len(source.constraints) + 1, "expected one extra floor row")
    row = model.constraints[-1]
    require(
        row.HasField("linear")
        and not row.enforcement_literal
        and list(row.linear.vars) == [goal]
        and list(row.linear.coeffs) == [1]
        and list(row.linear.domain) == [floor, MAX],
        "production floor differs from the checked source consequence",
    )
    prefix = cp_model_pb2.CpModelProto()
    prefix.CopyFrom(model)
    del prefix.constraints[-1]
    require(prefix == source, "removing the floor did not recover the exact source")
    return model


def experiment(case, seed, budget, floor_path=None):
    raw, search, pair_audit = make_candidate(case)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_index(source)
    require(
        search.objective == source.objective
        and search.solution_hint == source.solution_hint
        and search.variables == source.variables,
        "search formulation changed source interface",
    )
    engines = sorted({engine for engine, _, guard in task_list(source) if guard is None})
    certificates = [certify(source, eng)[1] for eng in engines]
    best = max(certificates, key=lambda c: c["floor"])
    floor = best["floor"]

    verification_model = bounded(source, goal, floor)
    joint_model = bounded(search, goal, floor)
    if floor_path is not None:
        verification_model = checked_floor_export(source, floor_path, goal, floor)
        joint_model = cp_model_pb2.CpModelProto()
        joint_model.CopyFrom(verification_model)
        joint_model.constraints.extend(search.constraints[len(source.constraints) :])
    joint, joint_values = optimize(joint_model, budget, seed)
    search_run, values = optimize(search, budget, seed, target=floor)
    for answer in (joint_values, values):
        if answer:
            require(answer[goal] >= floor and not replay(source, answer)["violations"], "invalid source assignment")

    check_run = None
    consumed = search_run["consumed"]
    if search_run["status"] != "OPTIMAL" and values and values[goal] == floor and consumed < budget:
        final = cp_model_pb2.CpModelProto()
        final.CopyFrom(verification_model)
        final.ClearField("solution_hint")
        final.solution_hint.vars.extend(range(len(values)))
        final.solution_hint.values.extend(values)
        check_run, answer = optimize(final, budget - consumed, seed)
        if answer:
            require(
                answer[goal] == floor and not replay(source, answer)["violations"], "invalid verification assignment"
            )
        consumed += check_run["consumed"]
    # A replayed feasible value together with an independently derived lower
    # bound can also certify the source optimum if no solver time remains.
    lower = max(x for x in (floor, search_run["bound"], check_run["bound"] if check_run else None) if x is not None)
    upper = search_run["incumbent"]
    return {
        "case": case,
        "seed": seed,
        "source_sha256": sha256(raw).hexdigest(),
        "original_hint": hint_values(source)[goal],
        **({"compiler_floor_export_sha256": model_hash(verification_model)} if floor_path is not None else {}),
        "optional_lag_rows": len(search.constraints) - len(source.constraints),
        "search_model_sha256": pair_audit["candidate_sha256"],
        "certificate": {k: best[k] for k in ("engine", "release", "finish_lag", "count", "capacity", "floor")},
        "joint": joint,
        "staged": {
            "search": search_run,
            "verification": check_run,
            "total_consumed": consumed,
            "replayed_incumbent": upper,
            "best_certified_bound": lower,
            "proved_optimum": upper is not None and upper == lower,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--seed", type=int, nargs="+", default=[0, 1])
    parser.add_argument("--case", choices=EXPORTS, nargs="+", default=["native", "sorted"])
    parser.add_argument("--floor-model", type=Path, help="use a compiler floor export for a single matching case")
    args = parser.parse_args()
    require(args.floor_model is None or len(args.case) == 1, "one compiler floor export requires a single case")
    require(args.budget > 0 and math.isfinite(args.budget), "expected positive finite deterministic budget")
    require(not args.output.exists(), "output path already exists")
    results = []
    for case in args.case:
        for seed in args.seed:
            result = experiment(case, seed, args.budget, args.floor_model)
            results.append(result)
            print(
                case,
                seed,
                result["joint"]["status"],
                result["joint"]["incumbent"],
                result["staged"]["proved_optimum"],
                result["staged"]["total_consumed"],
                flush=True,
            )
    with args.output.open("x") as f:
        json.dump(
            {
                "ortools": ortools.__version__,
                "per_arm_budget": args.budget,
                "workers": 1,
                "absolute_and_relative_gap_limits": 0,
                "mip_compute_true_objective_bound": True,
                "runs": results,
            },
            f,
            indent=2,
        )
        f.write("\n")


if __name__ == "__main__":
    main()
