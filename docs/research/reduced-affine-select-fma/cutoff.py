"""Test the single remaining horizon against both exact archived exports."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_proto_ops import to_solver_model


def decide(path, expected_digest, budget):
    raw = gzip.decompress(path.read_bytes())
    digest = sha256(raw).hexdigest()
    if digest != expected_digest:
        raise ValueError(f"{path}: model digest differs from receipt")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    (goal,) = proto.objective.vars
    if goal < 0 or proto.variables[goal].name != "makespan" or list(proto.objective.coeffs) != [1]:
        raise ValueError("expected the original makespan objective")
    if proto.objective.domain:
        raise ValueError("a restricted objective domain requires an explicit feasibility conversion")
    proto.ClearField("objective")
    proto.ClearField("solution_hint")
    row = proto.constraints.add(name="decision_cutoff_77").linear
    row.vars.append(goal)
    row.coeffs.append(1)
    row.domain.extend([-(2**63), 77])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 120
    solver.parameters.linearization_level = 2
    status = solver.status_name(solver.solve(to_solver_model(proto)))
    response = solver.response_proto
    return {
        "model": path.name.split(".")[0],
        "source_sha256": digest,
        "decision_sha256": sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        "cutoff": 77,
        "status": status,
        "deterministic_budget": budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=8)
    args = parser.parse_args()
    root = Path(__file__).parent
    receipt = json.loads((root / "receipt.json").read_text())
    for row in receipt["matched"]:
        result = decide(root / f"{row['arm']}.pb.gz", row["model_sha256"], args.budget)
        print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
