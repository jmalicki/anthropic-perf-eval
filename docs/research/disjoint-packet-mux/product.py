"""Check every implementation pair on an exported native disjoint-choice model."""

import argparse
import itertools
import json
from hashlib import sha256
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_schedule_crossover import verify_assignment


def run(path, output, budget):
    raw = path.read_bytes()
    model_proto = cp_model_pb2.CpModelProto.FromString(raw)
    variables = {var.name: index for index, var in enumerate(model_proto.variables)}
    rows = []
    for mux, bank in itertools.product(range(2), range(3)):
        model = load_model(model_proto)
        for name in (f"alt_0_{mux}", f"alt_1_{bank}"):
            model.add(model.get_bool_var_from_proto_index(variables[name]) == 1)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.interleave_search = True
        solver.parameters.randomize_search = True
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        row = dict(
            mux=mux,
            bank=bank,
            status=solver.status_name(status),
            bound=solver.best_objective_bound,
            deterministic_time=solver.response_proto.deterministic_time,
        )
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            values = list(solver.response_proto.solution)
            verify_assignment(model_proto, values)
            replay = output / f"replay-{mux}-{bank}"
            replay.mkdir(parents=True, exist_ok=True)
            (replay / "model.pb").write_bytes(raw)
            (replay / "solution.json").write_text(json.dumps(values) + "\n")
            row.update(cycles=solver.objective_value, checked_coordinates=len(values))
        rows.append(row)
    return dict(model_sha256=sha256(raw).hexdigest(), budget=budget, rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    print(json.dumps(run(args.model, args.output, args.budget), indent=2))
