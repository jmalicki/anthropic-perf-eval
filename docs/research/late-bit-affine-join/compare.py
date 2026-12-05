"""Run the four matched native-objective arms. Only the selected implementation is pinned."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model


def implementations(model):
    result = []
    for row in model.constraints:
        if not row.name.startswith("alt_one_"):
            continue
        group = len(result)
        indices = list(row.exactly_one.literals)
        if (
            row.name != f"alt_one_{group}"
            or row.enforcement_literal
            or not row.HasField("exactly_one")
            or [model.variables[i].name for i in indices]
            != [f"alt_{group}_0", f"alt_{group}_1"]
        ):
            raise ValueError(f"unexpected alternative shape at {row.name}")
        result.append(indices)
    return result


def pin(model, index, tick):
    row = model.constraints.add().linear
    row.vars.append(index)
    row.coeffs.append(1)
    row.domain.extend([tick, tick])


def solve(model, budget):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.linearization_level = 2
    status = solver.solve(load_model(model))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    return solver, solver.status_name(status), list(solver.response_proto.solution)


def compare(source, output, arm):
    raw = source.read_bytes()
    original = pb.CpModelProto.FromString(raw)
    groups = implementations(original)
    if len(groups) != (0 if arm == "source" else 7):
        raise ValueError("unexpected compiler admission for the recorded input")
    model = pb.CpModelProto()
    model.CopyFrom(original)
    if arm in ("original", "forced"):
        chosen = 0 if arm == "original" else 1
        for pair in groups:
            pin(model, pair[chosen], 1)
    solver, status, values = solve(model, 3.0)
    result = {
        "arm": arm,
        "source_sha256": sha256(raw).hexdigest(),
        "status": status,
        "best_bound": solver.best_objective_bound,
        "objective": solver.objective_value if values else None,
        "groups": len(groups),
        "selected": sum(values[pair[1]] for pair in groups) if values else None,
        "budget": 3.0,
        "deterministic": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
    }
    output.mkdir()
    (output / "report.json").write_text(json.dumps(result, indent=2))
    if values:
        (output / "solution.json").write_text(json.dumps(values))
        (output / "model.pb").write_bytes(raw)
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("arm", choices=("source", "original", "forced", "open"))
    args = parser.parse_args()
    compare(args.model, args.output, args.arm)
