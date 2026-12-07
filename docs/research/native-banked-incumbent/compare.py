"""Compare a native calendar hint and its independently justified makespan floor."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_proto_ops import solve
from scripts.research.cpsat_schedule_crossover import verify_assignment

STUDIES = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STUDIES / "boolean-digit-choice"))
from endpoint_floor import source_floor


def measure(raw, witness, floor, budget):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    (goal,) = model.objective.vars
    if witness is not None:
        verify_assignment(model, witness)
        model.ClearField("solution_hint")
        model.solution_hint.vars.extend(range(len(witness)))
        model.solution_hint.values.extend(witness)
    if floor is not None:
        row = model.constraints.add()
        row.name = "certified_endpoint_floor"
        row.linear.vars.append(goal)
        row.linear.coeffs.append(1)
        row.linear.domain.extend([floor, 2**63 - 1])
    status, objective, bound, response, _ = solve(model, dtime=budget, workers=1, wall=7200, params={"random_seed": 0})
    if status in ("FEASIBLE", "OPTIMAL"):
        verify_assignment(model, list(response.solution))
    return {
        "status": status,
        "objective": objective,
        "bound": bound,
        "deterministic_budget": budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "matches_transferred_assignment": list(response.solution) == witness if witness is not None else None,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", type=Path)
    ap.add_argument(
        "calendar_hint", type=Path, help="same source model carrying the compiler calendar as a partial hint"
    )
    ap.add_argument("--save-assignment", type=Path, help="write the completed assignment for native replay")
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    raw = args.model.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    partial = cp_model_pb2.CpModelProto.FromString(args.calendar_hint.read_bytes())
    primary_count = len(partial.solution_hint.vars)
    if not primary_count:
        raise ValueError("missing native calendar")
    original = cp_model_pb2.CpModelProto()
    original.CopyFrom(model)
    original.ClearField("solution_hint")
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(partial)
    candidate.ClearField("solution_hint")
    if candidate != original:
        raise ValueError("the two source models differ outside the hint")
    status, _, _, completion, _ = solve(
        partial, dtime=1, workers=1, wall=7200, params={"random_seed": 0, "fix_variables_to_their_hinted_value": True}
    )
    if status not in ("OPTIMAL", "FEASIBLE"):
        raise ValueError(f"exact calendar completion returned {status}")
    witness = list(completion.solution)
    verify_assignment(model, witness)
    encoded = json.dumps(witness, separators=(",", ":")).encode()
    if args.save_assignment:
        args.save_assignment.write_bytes(encoded)
    (goal,) = model.objective.vars
    upper = witness[goal]
    proof = source_floor(raw, "banked native", upper, launch_width=5, allow_unowned=True)
    result = {
        "source_sha256": sha256(raw).hexdigest(),
        "assignment_sha256": sha256(encoded).hexdigest(),
        "witness_cycles": upper,
        "completion": {
            "primary_values": primary_count,
            "total_values": len(witness),
            "deterministic_time": completion.deterministic_time,
        },
        "endpoint": proof,
        "arms": {},
    }
    for name, hint, floor in (
        ("original", None, None),
        ("calendar", witness, None),
        ("calendar_and_floor", witness, proof["unconditional_floor"]),
    ):
        result["arms"][name] = measure(raw, hint, floor, args.budget)
        print(name, result["arms"][name], flush=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
