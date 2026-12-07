"""Compare native model incumbents and bounds on matching deterministic budgets."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model


def solve(path, output, budget):
    raw = path.read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    finishes = [i for i, variable in enumerate(proto.variables) if variable.name == "makespan"]
    objective = proto.objective
    if (
        len(finishes) != 1
        or list(objective.vars) != finishes
        or list(objective.coeffs) != [1]
        or objective.scaling_factor != 1
        or objective.offset != 0
    ):
        raise ValueError("expected direct minimization of the native makespan")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.interleave_search = True
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(load_model(proto))
    response = solver.response_proto
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    solution = json.dumps(list(response.solution), separators=(",", ":"))
    if feasible:
        (output / "solution.json").write_text(solution + "\n")
        (output / "model.pb").write_bytes(raw)
    return {
        "sha256": sha256(raw).hexdigest(),
        "status": solver.status_name(status),
        "cycles": response.objective_value if feasible else None,
        "bound": response.best_objective_bound,
        "consumed_deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "solution_sha256": sha256(solution.encode()).hexdigest() if feasible else None,
        "changed_hint_values": (
            sum(
                response.solution[i] != value
                for i, value in zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True)
            )
            if feasible
            else None
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    rows = {}
    for name, path in (("original", args.original), ("candidate", args.candidate)):
        output = args.out / name
        output.mkdir()
        rows[name] = solve(path, output, args.budget)
        print(json.dumps({"arm": name, **rows[name]}), flush=True)
    (args.out / "receipt.json").write_text(
        json.dumps(
            {"ortools": ortools.__version__, "requested_deterministic_time": args.budget, "arms": rows}, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
