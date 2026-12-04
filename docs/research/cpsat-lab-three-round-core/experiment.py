"""Remove native constraint families while preserving all interval definitions."""

import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_proto_ops import to_solver_model

STUDY = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"
FAMILIES = (
    "scratch",
    "capacity",
    "no_overlap",
    "cumul_valu",
    "cumul_alu",
    "cumul_load",
    "cumul_store",
    "cumul_flow",
    "shift",
    "lane",
    "completion",
    "prec",
    "max",
    "makespan",
    "consumer",
    "select",
    "cse",
    "const",
    "unnamed",
    "other",
)


def family(row):
    kind = row.WhichOneof("constraint")
    if kind == "interval":
        return None  # cumulative and no-overlap rows reference original indices
    name = row.name
    if name == "cumul_scratch" or name.startswith("scratch_"):
        return "scratch"
    if kind == "cumulative":
        return name
    if kind == "no_overlap":
        return "no_overlap"
    if not name:
        return "unnamed"
    head = name.split("_")[0]
    return head if head in FAMILIES else "other"


def model_without(raw, removed):
    p = cp_model_pb2.CpModelProto.FromString(raw)
    p.ClearField("solution_hint")
    idx = next(i for i, v in enumerate(p.variables) if v.name == "makespan")
    counts = {}
    for row in p.constraints:
        group = family(row)
        if group in removed:
            counts[group] = counts.get(group, 0) + 1
            row.ClearField(row.WhichOneof("constraint"))
    cap = p.constraints.add(name="target_makespan_at_most_53").linear
    cap.vars.append(idx)
    cap.coeffs.append(1)
    cap.domain.extend([-(1 << 63), 53])
    return p, counts


def solve(raw, removed):
    p, counts = model_without(raw, removed)
    model = to_solver_model(p)
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.max_deterministic_time = 0.2
    params.max_time_in_seconds = 120
    status = solver.status_name(solver.solve(model))
    r = solver.response_proto
    return {
        "removed": sorted(removed),
        "removed_counts": counts,
        "status": status,
        "dtime": r.deterministic_time,
        "branches": r.num_branches,
        "wall_seconds": r.wall_time,
        "backstop_seconds": 120,
        "incumbent": r.objective_value if status in ("FEASIBLE", "OPTIMAL") else None,
    }


def main():
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    print(
        json.dumps(
            {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "strategy": "single deletions and greedy cumulative deletion",
                "seed": 0,
                "budget_per_run": 0.2,
            }
        ),
        flush=True,
    )
    print(json.dumps({"phase": "control", **solve(raw, set())}), flush=True)
    for group in FAMILIES:
        print(json.dumps({"phase": "single", "trial": group, **solve(raw, {group})}), flush=True)
    removed = set()
    for group in FAMILIES:
        result = solve(raw, removed | {group})
        if result["status"] == "INFEASIBLE":
            removed.add(group)
        print(json.dumps({"phase": "greedy", "trial": group, **result}), flush=True)
    print(json.dumps({"phase": "final", "removed": sorted(removed)}), flush=True)


if __name__ == "__main__":
    main()
