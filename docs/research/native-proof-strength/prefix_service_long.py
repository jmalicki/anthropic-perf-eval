"""Give the unrestricted prefix-service formulation a longer deterministic budget."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from prefix_service import build
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment


class Incumbents(cp_model.CpSolverSolutionCallback):
    def __init__(self):
        super().__init__()
        self.events = []

    def on_solution_callback(self):
        self.events.append(
            {
                "incumbent": self.objective_value,
                "bound": self.best_objective_bound,
                "deterministic_time": self.deterministic_time,
            }
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--budget", type=float, default=64)
    args = p.parse_args()
    require(0 < args.budget < float("inf"), "expected positive finite deterministic budget")
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    objective = makespan_objective(source)
    old_hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    _, candidate, construction = build(raw, 14)
    args.output.mkdir()
    solver = cp_model.CpSolver()
    params = {
        "num_workers": 1,
        "random_seed": 0,
        "max_deterministic_time": args.budget,
        "relative_gap_limit": 0,
        "absolute_gap_limit": 0,
        "mip_compute_true_objective_bound": True,
    }
    for name, value in params.items():
        setattr(solver.parameters, name, value)
    bounds = []
    solver.best_bound_callback = bounds.append
    incumbents = Incumbents()
    status = solver.status_name(solver.solve(to_solver_model(candidate), incumbents))
    response = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(response.solution_info)
    has_solution = status in ("FEASIBLE", "OPTIMAL")
    report = {
        "source_sha256": construction["source_sha256"],
        "model_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
        "ortools_version": ortools.__version__,
        "parameters": params,
        "status": status,
        "incumbent": response.objective_value if has_solution else None,
        "observed_bound": response.best_objective_bound if has_solution else (bounds[-1] if bounds else None),
        "incumbent_events": incumbents.events,
        "bound_events": bounds,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
    }
    if has_solution and response.objective_value < old_hint[objective]:
        values = list(response.solution)[: len(source.variables)]
        verify_assignment(source, values)
        require(values[objective] == response.objective_value, "original makespan mismatch")
        (args.output / "model.pb").write_bytes(raw)
        (args.output / "solution.json").write_text(json.dumps(values) + "\n")
        report["source_assignment_verified"] = True
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
