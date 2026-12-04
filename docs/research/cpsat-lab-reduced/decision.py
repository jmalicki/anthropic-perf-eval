"""Matched native-model target decision after a CP-SAT Lab comparison."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop


def solve(path, target, budget, solution_path):
    compressed = path.read_bytes()
    raw = gzip.decompress(compressed) if path.suffix == ".gz" else compressed
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    idx = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
    row = proto.constraints.add()
    row.name = "lab_target_makespan"
    row.linear.vars.append(idx)
    row.linear.coeffs.append(1)
    row.linear.domain.extend([cp_model.INT_MIN, target])
    model = to_solver_model(proto)
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.interleave_search = True
    p.randomize_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 300

    class Capture(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.solutions = []

        def on_solution_callback(self):
            self.solutions.append((self.objective_value, self.best_objective_bound, self.deterministic_time))

    callback = Capture()
    status = solver.status_name(solver.solve(model, callback))
    r = solver.response_proto
    if status in ("FEASIBLE", "OPTIMAL"):
        with solution_path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(list(r.solution)) + "\n")
    return {
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "target": target,
        "status": status,
        "objective": r.objective_value if status in ("FEASIBLE", "OPTIMAL") else None,
        "bound": r.best_objective_bound if status in ("FEASIBLE", "OPTIMAL") else None,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "integer_propagations": r.num_integer_propagations,
        "lp_iterations": r.num_lp_iterations,
        "deterministic_budget": budget,
        "deterministic_time": r.deterministic_time,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 300),
        "solutions": callback.solutions,
        "parameters": str(p),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("baseline", type=Path)
    ap.add_argument("candidate", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--target", type=int, default=133)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    for source in (args.baseline, args.candidate):
        if not source.is_file():
            ap.error(f"input model is not a file: {source}")
    try:
        args.output.mkdir()
    except OSError as exc:
        ap.error(f"output must be a new directory with an existing parent: {exc}")
    result = {}
    for label, path in (("baseline", args.baseline), ("candidate", args.candidate)):
        result[label] = solve(path, args.target, args.budget, args.output / f"{label}.solution.json")
        print(label, json.dumps(result[label]), flush=True)
    with (args.output / "decision.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
