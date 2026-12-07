"""Match source, scalar floor, and guarded interval cuts on exact native input."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from service import read_model

from joint_flow import hint_values, replay
from scripts.research.cpsat_proto_ops import solve

args = argparse.ArgumentParser(description=__doc__)
args.add_argument("source", type=Path)
args.add_argument("strengthened", type=Path)
args.add_argument("out", type=Path)
args.add_argument("floor", type=int)
args = args.parse_args()
root = args.out
root.mkdir(parents=True, exist_ok=True)
raw = read_model(args.source)
source = cp_model_pb2.CpModelProto.FromString(raw)
guarded = cp_model_pb2.CpModelProto.FromString(read_model(args.strengthened))
f = source.objective.vars[0]
witness = hint_values(source)
assert not replay(source, witness)["violations"]
assert source.objective == guarded.objective
assert all(guarded.variables[i] == v for i, v in enumerate(source.variables))
assert all(guarded.constraints[i] == c for i, c in enumerate(source.constraints))
assert hint_values(guarded)[: len(witness)] == witness

floor = cp_model_pb2.CpModelProto.FromString(raw)
row = floor.constraints.add(name="matched_interval_service_floor").linear
row.vars.append(f)
row.coeffs.append(1)
row.domain.extend([args.floor, (1 << 63) - 1])

print(
    json.dumps(
        {
            "sha256": sha256(raw).hexdigest(),
            "witness": len(witness),
            "original_rows": len(source.constraints),
            "requested_dtime": 2,
        }
    ),
    flush=True,
)
for name, model in (("source", source), ("floor", floor), ("floor_and_windows", guarded)):
    full_hint = hint_values(model)
    assert full_hint[: len(witness)] == witness
    assert not replay(model, full_hint)["violations"]
    status, objective, bound, response, _ = solve(
        model,
        dtime=2,
        workers=1,
        wall=180,
        params={"random_seed": 0, "randomize_search": True, "linearization_level": 2, "cp_model_probing_level": 2},
    )
    values = list(response.solution)
    if values:
        assert not replay(model, values)["violations"]
        assert not replay(source, values[: len(witness)])["violations"]
        (root / f"{name}-solution.json").write_text(json.dumps(values[: len(witness)]))
    print(
        json.dumps(
            {
                "arm": name,
                "status": status,
                "objective": objective,
                "bound": bound,
                "deterministic_time": response.deterministic_time,
                "reuses_checked_source_assignment": values[: len(witness)] == witness,
                "variables": len(model.variables),
                "rows": len(model.constraints),
            }
        ),
        flush=True,
    )
