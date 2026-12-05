"""Compare preparation and direct search on one original minimization model."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path

from cpsat_lab import prepare_issue_hint
from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model


def compare(raw, cutoff, output):
    output.mkdir()
    prepared = prepare_issue_hint(raw, objective_limit=cutoff, projection_budget=0.75, completion_budget=0.3)
    report = {
        "model_sha256": sha256(raw).hexdigest(),
        "cutoff": cutoff,
        "issue_clocks": prepared.clocks,
        "projection": prepared.projection,
        "completion": prepared.completion,
        "preparation_dtime": prepared.deterministic_time,
    }
    if prepared.completion in ("OPTIMAL", "FEASIBLE"):
        hint = pb.CpModelProto.FromString(prepared.model)
        values = list(hint.solution_hint.values)
        report["prepared_makespan"] = values[hint.objective.vars[0]]
        (output / "hint.json").write_text(json.dumps(values))
    for arm, model, charge in (("direct", raw, 0.0), ("prepared", prepared.model, prepared.deterministic_time)):
        remaining = 2 - charge
        if remaining <= 0:
            report[arm] = {
                "status": "BUDGET_EXHAUSTED",
                "makespan": None,
                "bound": None,
                "dtime": 0.0,
                "branches": 0,
            }
            continue
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = remaining
        status = solver.solve(load_model(pb.CpModelProto.FromString(model)))
        report[arm] = {
            "status": solver.status_name(status),
            "makespan": solver.objective_value if solver.response_proto.solution else None,
            "bound": solver.best_objective_bound,
            "dtime": solver.response_proto.deterministic_time,
            "branches": solver.num_branches,
        }
        if arm == "prepared" and solver.response_proto.solution:
            (output / "solution.json").write_text(json.dumps(list(solver.response_proto.solution)))
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("cutoff", type=int)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    compare(gzip.decompress(raw) if args.source.suffix == ".gz" else raw, args.cutoff, args.output)
