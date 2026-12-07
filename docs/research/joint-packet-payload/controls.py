"""Solve the same native packet bank model with its implementation pinned or open."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def compare(path, budget, *, arms=("bank", "direct", "copies"), verify=("copies",), replay_directory=None):
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    original = cp_model_pb2.CpModelProto.FromString(raw)
    names = [variable.name for variable in original.variables]
    keys = [names.index(f"alt_0_{i}") for i in range(3)]
    results = []
    for label, index in [*((name, i) for i, name in enumerate(arms)), ("open", None)]:
        model = load_model(original)
        if index is not None:
            model.add(model.get_bool_var_from_proto_index(keys[index]) == 1)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.interleave_search = True
        solver.parameters.randomize_search = True
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        row = dict(
            arm=label,
            status=solver.status_name(status),
            bound=solver.best_objective_bound,
            deterministic_time=solver.response_proto.deterministic_time,
        )
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            values = solver.response_proto.solution
            if label in verify:
                # Check the entire transferred vector on the byte-exact unrestricted source.
                replay = load_model(original)
                replay.clear_hints()
                for variable, value in enumerate(values):
                    replay.add_hint(replay.get_int_var_from_proto_index(variable), value)
                checker = cp_model.CpSolver()
                checker.parameters.num_workers = 1
                checker.parameters.max_deterministic_time = budget
                checker.parameters.fix_variables_to_their_hinted_value = True
                replay_status = checker.solve(replay)
                if replay_status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    raise ValueError("fixed implementation failed unrestricted assignment replay")
                if list(checker.response_proto.solution) != list(values):
                    raise ValueError("replay changed the transferred assignment")
                if replay_directory is not None:
                    target = replay_directory / label
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "model.pb").write_bytes(raw)
                    (target / "solution.json").write_text(json.dumps(list(values)))
                row["verified_open_coordinates"] = len(values)
                row["verified_open_cycles"] = checker.objective_value
            row.update(
                cycles=solver.objective_value,
                selected=[i for i, k in enumerate(keys) if values[k]],
                absent=sum(n.startswith("alt_present_") and not v for n, v in zip(names, values, strict=True)),
            )
        results.append(row)
    return dict(sha256=hashlib.sha256(raw).hexdigest(), budget=budget, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", type=Path)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    print(json.dumps([compare(path, args.budget) for path in args.models], indent=2))
