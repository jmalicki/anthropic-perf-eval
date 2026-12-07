"""Run the matched-budget shared-cutoff hint experiment."""

import json, pickle, sys
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop

path = Path(sys.argv[1])


def model(size):
    return to_solver_model(cp_model_pb2.CpModelProto.FromString((path / f"model-{size}.pb").read_bytes()))


def metadata(size):
    with open(path / f"meta-{size}.pkl", "rb") as f:
        return pickle.load(f)


def solve(m, budget):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 1
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 300
    status = solver.status_name(solver.solve(m))
    r = solver.response_proto
    result = {
        "status": status,
        "deterministic_budget": budget,
        "consumed": r.deterministic_time,
        "branches": r.num_branches,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 300),
    }
    return solver, result


coarse, fine = metadata(4), metadata(8)
base, control = solve(model(8), 6.0)
print("baseline", json.dumps(control), flush=True)
coarse_model = model(4)
cs, cr = solve(coarse_model, 0.5)
print("coarse", json.dumps(cr), flush=True)
if cr["status"] not in ("OPTIMAL", "FEASIBLE") or cr["consumed"] >= 6:
    raise RuntimeError("coarse solve unavailable within shared budget")
selected = {
    key
    for idx, members in zip(coarse["indices"], coarse["members"], strict=True)
    for key in members[: cs.value(coarse_model.get_int_var_from_proto_index(idx))]
}
common = set(coarse["ends"]) & set(fine["ends"])


def value(key):
    job, cut = key
    if coarse["upper"][job] <= cut:
        return 1
    if coarse["lower"][job] > cut:
        return 0
    return int(key in selected)


fm = model(8)
hinted = 0
for idx, members in zip(fine["indices"], fine["members"], strict=True):
    if all(cut in common for _, cut in members):
        fm.add_hint(fm.get_int_var_from_proto_index(idx), sum(value(key) for key in members))
        hinted += 1
fs, fr = solve(fm, 6 - cr["consumed"])
fr.update({"hinted_count_variables": hinted, "shared_consumed": cr["consumed"] + fr["consumed"]})
print("guided", json.dumps(fr), flush=True)
(path / "result.json").write_text(json.dumps({"baseline": control, "coarse": cr, "guided": fr}, indent=2) + "\n")
