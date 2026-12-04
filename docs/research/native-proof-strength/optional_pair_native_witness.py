"""Capture or independently replay the 8d reduced-native affine incumbent."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import load_model, snapshot
from endpoint import require
from joint_flow import replay
from optional_pair_reduced_calibration import make_candidate

WITNESS_SHA256 = "4fc1f9f9b6d310eda263d545878fae2a5e1fe7e0419eb28a4c10181a5d3c2b94"


def verify(payload):
    raw, candidate, audit = make_candidate("native")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    require(payload["source_sha256"] == audit["source_sha256"], "source digest mismatch")
    require(payload["candidate_sha256"] == audit["candidate_sha256"], "candidate digest mismatch")
    assignment = payload["assignment"]
    source_check = replay(source, assignment)
    candidate_check = replay(candidate, assignment)
    require(not source_check["violations"], "original source assignment failed replay")
    require(not candidate_check["violations"], "candidate assignment failed replay")
    objective = source.objective
    require(
        list(objective.coeffs) == [1] and objective.scaling_factor == 1 and objective.offset == 0,
        "unexpected objective",
    )
    value = assignment[objective.vars[0]]
    require(value == payload["objective"], "objective mismatch")
    require(value == 79, "expected the recorded 79-cycle witness")
    return {
        "source_sha256": audit["source_sha256"],
        "candidate_sha256": audit["candidate_sha256"],
        "objective": value,
        "variables": len(assignment),
        "source_replay": source_check,
        "candidate_replay": candidate_check,
    }


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--capture", type=Path)
    group.add_argument("--replay", type=Path)
    args = parser.parse_args()
    if args.replay:
        compressed = args.replay.read_bytes()
        require(sha256(compressed).hexdigest() == WITNESS_SHA256, "witness digest mismatch")
        payload = json.loads(gzip.decompress(compressed))
        print(json.dumps({"witness_sha256": sha256(compressed).hexdigest(), **verify(payload)}), flush=True)
        return
    args.capture.mkdir(parents=True, exist_ok=False)
    raw, candidate, audit = make_candidate("native")
    model = load_model(candidate)
    require(sha256(snapshot(model)).hexdigest() == audit["candidate_sha256"], "candidate snapshot changed")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 8
    solver.parameters.absolute_gap_limit = 0
    solver.parameters.relative_gap_limit = 0
    solver.parameters.mip_compute_true_objective_bound = True
    solver.best_bound_callback = lambda _: None
    status = solver.solve(model)
    require(status in (cp_model.OPTIMAL, cp_model.FEASIBLE), "no solution to capture")
    payload = {
        "source_sha256": sha256(raw).hexdigest(),
        "candidate_sha256": audit["candidate_sha256"],
        "objective": int(solver.objective_value),
        "assignment": list(solver.response_proto.solution),
    }
    verification = verify(payload)
    witness = gzip.compress(json.dumps(payload, separators=(",", ":")).encode(), mtime=0)
    require(sha256(witness).hexdigest() == WITNESS_SHA256, "unexpected witness digest")
    with (args.capture / "witness.json.gz").open("xb") as f:
        f.write(witness)
    response = solver.response_proto
    receipt = {
        "ortools_version": ortools.__version__,
        "budget": 8,
        "workers": 1,
        "seed": 0,
        "status": solver.status_name(status),
        "incumbent": solver.objective_value,
        "bound": solver.best_objective_bound,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "witness_sha256": sha256(witness).hexdigest(),
        "verification": verification,
    }
    with (args.capture / "receipt.json").open("x") as f:
        json.dump(receipt, f, indent=2)
        f.write("\n")
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
