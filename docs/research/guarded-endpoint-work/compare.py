"""Replay the original 932-cycle native assignment and compare matched endpoint cuts."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))
from guarded_work import strengthen
from joint_flow import hint_values, replay


def run(raw, witness, *, budget, root=False):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    if witness is not None and replay(model, witness)["violations"]:
        raise ValueError("the original complete assignment fails the selected model")
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.random_seed = 0
    p.num_workers = 1
    p.max_deterministic_time = budget
    p.stop_after_presolve = root
    if not root:
        p.linearization_level = 2
        p.randomize_search = True
        p.cp_model_probing_level = 0
        p.interleave_search = True
    status = solver.solve(load_model(model))
    assignment = list(solver.response_proto.solution)
    if assignment and replay(model, assignment)["violations"]:
        raise ValueError("solver incumbent violates original or appended rows")
    return {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "incumbent": assignment[model.objective.vars[0]] if assignment else None,
        "bound": solver.best_objective_bound,
        "identical_witness": bool(assignment and assignment == witness),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    source_sha = sha256(raw).hexdigest()
    if source_sha != "df59e6e9aac1774f6090ca498d85ad36f91141a7f4c95d0c41a9d1c7533bf8f4":
        raise ValueError("study expects the pinned native model; guarded_work.py accepts other models")
    priced, proof = strengthen(raw)
    assert proof["added"] and proof["floor"] == 887
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = source.objective.vars[0]
    witness = hint_values(source)
    plain = cp_model_pb2.CpModelProto.FromString(raw)
    floor = plain.constraints.add(name="source_global_floor").linear
    floor.vars.append(goal)
    floor.coeffs.append(1)
    floor.domain.extend([proof["floor"], (1 << 63) - 1])
    arms = {"original": raw, "floor": plain.SerializeToString(), "priced": priced}
    full = {kind: run(data, witness, budget=2) for kind, data in arms.items()}
    assert all(r["incumbent"] == 932 and r["identical_witness"] for r in full.values())
    conditions = [
        var
        for var, weight in proof["signed_coefficients"]
        if weight == 8 and source.variables[var].name.startswith("select_choice_")
    ][:8]
    assert len(conditions) == 8 and not any(witness[choice] for choice in conditions)
    probes = []
    for count in (7, 8):
        for kind in ("floor", "priced"):
            model = cp_model_pb2.CpModelProto.FromString(arms[kind])
            model.variables[goal].domain[:] = [887, 887]
            for var in conditions[:count]:
                model.variables[var].domain[:] = [1, 1]
            probes.append(
                {"count": count, "arm": kind, **run(model.SerializeToString(), None, budget=0.125, root=True)}
            )
    receipt = {
        "source": source_sha,
        "variables": len(source.variables),
        "original_rows": len(source.constraints),
        "priced_rows": len(cp_model_pb2.CpModelProto.FromString(priced).constraints),
        "startup": proof["startup"],
        "drain": proof["drain"],
        "charged_issues": proof["charged_issues"],
        "unconditional_work": proof["unconditional_work"],
        "idle": proof["idle"],
        "guard_counts": {
            prefix: sum(source.variables[i].name.startswith(prefix) for i, _ in proof["signed_coefficients"])
            for prefix in ("select_choice_", "cse_")
        },
        "full": full,
        "fixed": probes,
        "conditions": [source.variables[i].name for i in conditions],
    }
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt["full"], indent=2))


if __name__ == "__main__":
    main()
