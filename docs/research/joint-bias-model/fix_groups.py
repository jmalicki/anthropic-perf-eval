"""Compare the compact model and a literal-fixed slice of the expanded model."""

import argparse
import hashlib
import json
from pathlib import Path

from cpsat_lab._model import load_model
from ortools import __version__
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def load(path):
    raw = (path / "model.pb").read_bytes()
    receipt = json.loads((path / "receipt.json").read_text())
    assert hashlib.sha256(raw).hexdigest() == receipt["model_sha256"]
    model = load_model(cp_model_pb2.CpModelProto.FromString(raw))
    return model, receipt


def groups(model):
    result = {}
    for row in model.proto.constraints:
        if not row.name.startswith("alt_one_"):
            continue
        group = int(row.name.removeprefix("alt_one_"))
        literals = list(row.exactly_one.literals)
        names = [model.proto.variables[lit].name for lit in literals]
        assert names == [f"alt_{group}_{arm}" for arm in range(len(names))]
        result[group] = literals
    assert list(result) == list(range(len(result)))
    return result


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("shallow", type=Path)
parser.add_argument("expanded", type=Path)
parser.add_argument("out", type=Path)
args = parser.parse_args()
args.out.mkdir()
compact, left = load(args.shallow)
expanded, right = load(args.expanded)
before, after = groups(compact), groups(expanded)
left_stats = dict(left["transform_sites"])
right_stats = dict(right["transform_sites"])
assert len(before) == left_stats["factored-shallow-addresses"] == right_stats["factored-shallow-addresses"]
new_count = right_stats["packet-full-bias-choice"]
assert new_count > 0 and list(after.keys())[: len(before)] == list(before.keys())
assert all(len(before[g]) == len(after[g]) for g in before)
assert len(after) == len(before) + new_count
late = [after[g] for g in range(len(before), len(after))]
assert all(len(lits) == 2 for lits in late)
fixed = cp_model.CpModel()
fixed.proto.copy_from(expanded.proto)
for literals in late:
    fixed.add(fixed.get_bool_var_from_proto_index(literals[0]) == 1)

for mode, model, model_dir, source, selectors in [
    ("compact", compact, args.shallow, left, before),
    ("expanded", expanded, args.expanded, right, after),
    ("fixed-expanded", fixed, args.expanded, right, after),
]:
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.randomize_search = True
    p.interleave_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.max_deterministic_time = 4
    p.max_time_in_seconds = 480
    status = solver.solve(model)
    response = solver.response_proto
    incumbent = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    row = dict(
        mode=mode,
        solver=__version__,
        status=solver.status_name(status),
        bound=response.best_objective_bound,
        incumbent=response.objective_value if incumbent else None,
        consumed_deterministic_time=response.deterministic_time,
        requested_deterministic_time=4,
        variable_count=len(model.proto.variables),
        source_model_sha256=source["model_sha256"],
        constraint_count=len(model.proto.constraints),
        selected=[next(i for i, lit in enumerate(lits) if response.solution[lit]) for lits in selectors.values()]
        if incumbent
        else None,
    )
    dest = args.out / mode
    dest.mkdir()
    (dest / "receipt.json").write_text(json.dumps(row, indent=2) + "\n")
    if incumbent:
        # An assignment for the literal-fixed model also satisfies the source model.
        # Keep exact native proto bytes for the native replay API.
        (dest / "model.pb").write_bytes((model_dir / "model.pb").read_bytes())
        (dest / "solution.json").write_text(json.dumps(list(response.solution)) + "\n")
    print(json.dumps(row), flush=True)
