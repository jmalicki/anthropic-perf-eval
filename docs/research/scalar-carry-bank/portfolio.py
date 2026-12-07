"""Compare fixed full packet-bank implementations and their two-graph union."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def solve(directory, budget, out):
    raw = (directory / "model.pb").read_bytes()
    p = cp_model_pb2.CpModelProto.FromString(raw)
    (goal,) = p.objective.vars
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.interleave_search = True
    solver.parameters.linearization_level = 2
    status = solver.solve(load_model(p))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    result = dict(
        source_sha256=sha256(raw).hexdigest(),
        budget=budget,
        status=solver.status_name(status),
        cycles=int(solver.objective_value) if feasible else None,
        bound=max(p.variables[goal].domain[0], int(solver.best_objective_bound)),
        deterministic_time=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
    )
    out.mkdir(parents=True)
    if feasible:
        (out / "model.pb").symlink_to((directory / "model.pb").resolve())
        values = list(solver.response_proto.solution)
        (out / "solution.json").write_text(json.dumps(values))
        result["assignment_sha256"] = sha256((out / "solution.json").read_bytes()).hexdigest()
    (out / "solve.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="contains 0/model.pb and 1/model.pb")
    ap.add_argument("out", type=Path)
    ap.add_argument("--budget", type=float, default=2)
    args = ap.parse_args()
    results = {}
    for arm, limit, budget in (
        ("original", 0, args.budget),
        ("forced", 1, args.budget),
        ("open-original", 0, args.budget / 2),
        ("open-forced", 1, args.budget / 2),
    ):
        results[arm] = solve(args.root / str(limit), budget, args.out / arm)
        print(arm, results[arm], flush=True)
    opened = [results[k] for k in ("open-original", "open-forced")]
    results["open"] = dict(
        bound=min(r["bound"] for r in opened),
        cycles=min((r["cycles"] for r in opened if r["cycles"] is not None), default=None),
        deterministic_time=sum(r["deterministic_time"] for r in opened),
        budget=args.budget,
    )
    (args.out / "comparison.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
