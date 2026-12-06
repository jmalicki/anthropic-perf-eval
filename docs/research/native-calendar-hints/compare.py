"""Check priority-generated assignments and compare ordinary native objectives under matched budgets."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.priority_hint import prepare_priority_hint

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "late-bit-affine-join"
ENGINES = {"cumul_load", "cumul_store", "cumul_alu", "cumul_valu", "cumul_flow"}


def options(model, alternate):
    selected = []
    for row in model.constraints:
        if row.HasField("exactly_one"):
            original, replacement = row.exactly_one.literals
            selected.extend((replacement, ~original) if alternate else (original, ~replacement))
    return selected


def assignment_hash(values):
    return sha256(json.dumps(list(values), separators=(",", ":")).encode()).hexdigest()


def compare(arm, budget):
    raw = (ARCHIVE / ("raw.pb.gz" if arm == "raw" else "open.pb.gz")).read_bytes()
    source = gzip.decompress(raw)
    proto = pb.CpModelProto.FromString(source)
    resources = [i for i, c in enumerate(proto.constraints) if c.name in ENGINES]
    if len(resources) != len(ENGINES):
        raise ValueError("unexpected compiler resource count")
    # Both fixed arms use the same offered protobuf. Exactly-one implies the
    # complement, so the optimizer only needs the selected literal per group.
    if arm in ("original", "forced"):
        for lit in options(proto, arm == "forced")[::2]:
            row = proto.constraints.add().linear
            row.vars.append(max(lit, ~lit))
            row.coeffs.append(1)
            row.domain.extend([int(lit >= 0)] * 2)
    model_bytes = proto.SerializeToString(deterministic=True)
    results = []
    names = ("original", "forced") if arm == "open" else (arm,)
    for name in names:
        assume = options(proto, name == "forced")
        results.append(
            prepare_priority_hint(
                model_bytes, cumulatives=resources, assume=assume, completion_budget=min(0.25, budget / len(names))
            )
        )
    proposals = {k: r.report for k, r in zip(names, results, strict=True)}
    for name, prep in zip(names, results, strict=True):
        if prep.assignment:
            proposals[name]["assignment_sha256"] = assignment_hash(prep.assignment)
    feasible = [r for r in results if r.assignment]
    selected = min(feasible, key=lambda r: r.report["incumbent"]) if feasible else None
    summary = {
        "arm": arm,
        "source_sha256": sha256(source).hexdigest(),
        "budget": budget,
        "ortools": ortools.__version__,
        "seed": 0,
        "workers": 1,
        "linearization_level": 2,
        "preparations": proposals,
    }
    trials = []
    for prepared in (False, True):
        spent = sum(r.report["completion_deterministic_time"] for r in results) if prepared else 0
        remaining = budget - spent
        if remaining <= 0:
            trials.append(
                {"prepared": prepared, "status": "PREPARATION_EXHAUSTED", "preparation_deterministic_time": spent}
            )
            continue
        raw = selected.model if prepared and selected else model_bytes
        trial = pb.CpModelProto.FromString(raw)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = remaining
        solver.parameters.linearization_level = 2
        bounds = []
        solver.best_bound_callback = bounds.append
        status = solver.solve(load_model(trial))
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        r = solver.response_proto
        trials.append(
            {
                "prepared": prepared,
                "status": solver.status_name(status),
                "incumbent": r.objective_value if r.solution else None,
                "bound": r.best_objective_bound if r.solution else (bounds[-1] if bounds else None),
                "branches": r.num_branches,
                "preparation_deterministic_time": spent,
                "optimizer_deterministic_time": r.deterministic_time,
                "total_deterministic_time": spent + r.deterministic_time,
                "assignment_sha256": assignment_hash(r.solution) if r.solution else None,
            }
        )
    print(json.dumps({**summary, "trials": trials}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("raw", "original", "forced", "open", "all"), default="all")
    parser.add_argument("--budget", type=float, default=3)
    args = parser.parse_args()
    validate_budget(args.budget)
    for arm in ("raw", "original", "forced", "open") if args.arm == "all" else (args.arm,):
        compare(arm, args.budget)
