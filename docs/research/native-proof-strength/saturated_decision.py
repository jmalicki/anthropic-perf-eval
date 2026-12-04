"""Decide the zero vector-slack stratum with all original modes and stores free."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from optimizer import linear
from saturated_drain import build, couple_launch_and_drain
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import verify_assignment
from startup_compare import unique_variable


def decide(model, source, budget, output):
    require(
        model.HasField("objective") and not model.objective.domain and not model.HasField("floating_point_objective"),
        "expected an integer objective without a restricting objective domain",
    )
    model.ClearField("objective")
    model.ClearField("solution_hint")
    for name, value in (("makespan", 882), ("vector_service_slack", 0)):
        linear(model, "zero_slack_query", [(unique_variable(model, name), 1)], value, value)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    result = solver.solve(to_solver_model(model))
    require(result != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    r = solver.response_proto
    report = dict(
        sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        ortools_version=ortools.__version__,
        status=solver.status_name(result),
        budget=budget,
        deterministic_time=r.deterministic_time,
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        lp_iterations=r.num_lp_iterations,
    )
    if result in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(r.solution)[: len(source.variables)]
        verify_assignment(source, values)
        require(values[unique_variable(source, "makespan")] == 882, "expected an original 882 assignment")
        with output.open("x") as f:
            json.dump(values, f)
        report["original_882_assignment_verified"] = True
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("two_rows", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--budget", type=float, default=16)
    args = p.parse_args()
    require(0 < args.budget < float("inf"), "expected finite positive deterministic budget")
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    control, _, pooled, _ = build(raw, args.two_rows.read_bytes())
    _, coupled = couple_launch_and_drain(pooled, source)
    args.output.mkdir()
    for arm, model in (("control", control), ("coupled", coupled)):
        result = decide(model, source, args.budget, args.output / (arm + "-assignment.json"))
        print(json.dumps({arm: result}), flush=True)


if __name__ == "__main__":
    main()
