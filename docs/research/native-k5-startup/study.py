#!/usr/bin/env python3
"""Necessary K=5 H882 startup projection, with nested service floors."""

import argparse, gzip, hashlib, json, math, sys
from collections import Counter, defaultdict
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "docs/research/native-proof-strength"), str(ROOT)]
from endpoint import WEIGHT, objective_cap, read_model, tighten, require
from prefix import project, task_list
from prefix_idle import check_assignment, calendar
from choice_lags import add_choice_lags
from startup_choices import encoding_rows
from scripts.research.solver_budget import budget_stop

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"


def deficit_budget(model, before, scalars, vectors, width):
    """Factor the W4 and middle service shortfall into a shared three-lane budget."""
    deficits = [model.new_int_var(0, 3, "w4_compulsory_deficit")]
    model.add(sum(before) + deficits[0] == 134)
    for t in range(4, width):
        deficit = model.new_int_var(0, 3, f"middle_scalar_deficit_{t}")
        model.add(sum(vectors[t]) == 6)
        model.add(sum(scalars[t]) + deficit == 12)
        deficits.append(deficit)
    model.add(sum(deficits) <= 3)
    return deficits


def build(width, floors, split=False, *, factor_deficit=False):
    raw = read_model(ROOT / "docs/research/native-proof-strength/native-control.pb.gz")
    require(hashlib.sha256(raw).hexdigest() == SHA, "source mismatch")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    lags = add_choice_lags(p, booleans)
    objective_cap(p, 882)
    _, _, bounds, ordinary, guarded, _ = tighten(p)
    tasks = task_list(p)
    sym = {}
    model = project(p, bounds, ordinary, guarded, tasks, width, {1: 8, 2: 40, 3: 74}, artifacts=sym)
    enc = encoding_rows(p, model, sym["guards"])
    charge = Counter()
    for e, _, lit in tasks:
        if lit is not None:
            charge[lit] += WEIGHT.get(e, 0)
    kset = {
        lit
        for e, _, lit in tasks
        if e == "cumul_valu"
        and lit is not None
        and p.variables[max(lit, ~lit)].name.startswith(("select_choice_", "cse_sub_active_"))
    }
    require(len(kset) == 323 and all(lit >= 0 for lit in kset), "unexpected optional guards")
    by = defaultdict(list)
    by_alu = defaultdict(list)
    by_valu = defaultdict(list)
    core4 = []
    v4 = []
    for (i, t), v in sym["issues"].items():
        e, _, lit = tasks[i]
        weight = WEIGHT.get(e, 0)
        if not weight:
            continue
        iscore = lit is None or charge[lit] == charge[~lit]
        if factor_deficit:
            require(not (t < 4 and e == "cumul_valu" and lit in kset), "optional vector issue appears before tick 4")
        if iscore or (e == "cumul_valu" and lit in kset):
            by[t].append(weight * v)
            (by_alu if e == "cumul_alu" else by_valu)[t].append(v)
        if t < 4 and iscore:
            core4.append(weight * v)
            if e == "cumul_valu":
                v4.append(v)
    model.add(sum(sym["guards"][lit] for lit in kset) == 5)
    model.clear_objective()
    model.add(sum(core4) >= 131)
    model.add(sum(core4) <= 134)
    model.add(sum(v4) >= 12)
    model.add(sum(v4) <= 14)
    if factor_deficit:
        sym["deficits"] = deficit_budget(model, core4, by_alu, by_valu, width)
    else:
        model.add(sum(x for t in range(width) for x in by[t]) >= 60 * width - 109)
    if floors:
        for end in range(5, width + 1):
            model.add(sum(x for t in range(end) for x in by[t]) >= 60 * end - 109)
        for start in range(4, width):
            for end in range(start + 1, width + 1):
                model.add(sum(x for t in range(start, end) for x in by[t]) >= 60 * (end - start) - 3)
    if split:
        for t in range(4, width):
            model.add(sum(by_valu[t]) == 6)
        for start in range(4, width):
            for end in range(start + 1, width + 1):
                model.add(sum(x for t in range(start, end) for x in by_alu[t]) >= 12 * (end - start) - 3)
    return model, (p, bounds, ordinary, guarded, tasks), sym, by, v4, lags, enc


def read_hint(path, width):
    return read_hint_bytes(path.read_bytes(), width)


def read_hint_bytes(data, width):
    prior = json.loads(gzip.decompress(data))
    require(
        prior.get("source_sha256") == SHA and "assignment_hex" in prior and prior["width"] <= width,
        "hint must be a source-matched feasible prefix",
    )
    old, _, old_sym, _, old_v4, _, _ = build(prior["width"], prior["floors"], prior.get("split", False))
    branch = prior.get("valu4")
    require(branch is None or branch in (12, 13, 14), "invalid prior V4 branch")
    if branch is not None:
        old.add(sum(old_v4) == branch)
    vals = bytes.fromhex(prior["assignment_hex"])
    check_assignment(old, vals)
    return old_sym, vals


def write_receipt(path, receipt):
    data = gzip.compress(json.dumps(receipt, sort_keys=True).encode(), mtime=0)
    with path.open("xb") as stream:
        stream.write(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, choices=[5, 6, 7], required=True)
    ap.add_argument("--budget", type=float, default=12)
    ap.add_argument("--floors", action="store_true")
    ap.add_argument("--split", action="store_true")
    ap.add_argument("--hint", type=Path)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--valu4", type=int, choices=[12, 13, 14])
    args = ap.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        ap.error("budget must be finite and positive")
    m, source, sym, by, v4, lags, enc = build(args.width, args.floors, args.split)
    if args.valu4 is not None:
        m.add(sum(v4) == args.valu4)
    hinted = 0
    if args.hint:
        old_sym, vals = read_hint(args.hint, args.width)
        for family in ("thresholds", "guards", "issues"):
            for key, var in sym[family].items():
                if key in old_sym[family]:
                    m.add_hint(var, vals[old_sym[family][key].index])
                    hinted += 1
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = 600
    status = solver.solve(m)
    r = solver.response_proto
    name = solver.status_name(status)
    out = dict(
        source_sha256=SHA,
        width=args.width,
        floors=args.floors,
        split=args.split,
        valu4=args.valu4,
        status=name,
        deterministic_time=r.deterministic_time,
        deterministic_budget=args.budget,
        wall_backstop=600,
        wall_time=r.wall_time,
        stop=budget_stop(name, r.deterministic_time, args.budget, r.wall_time, 600),
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        variables=len(m.proto.variables),
        constraints=len(m.proto.constraints),
        hinted_variables=hinted,
        lags=lags,
        encoding=enc,
    )
    if name in ("OPTIMAL", "FEASIBLE"):
        vals = list(r.solution)
        check_assignment(m, vals)
        engines, core = calendar(source, sym, args.width, vals)
        counted = [sum(solver.value(x) for x in by[t]) for t in range(args.width)]
        out.update(
            engine_counts=engines,
            core_lanes=core,
            counted_lanes=counted,
            core_valu_first4=sum(solver.value(v) for v in v4),
            assignment_hex=bytes(vals).hex(),
        )
    write_receipt(args.output, out)
    print(json.dumps({k: v for k, v in out.items() if k != "assignment_hex"}), flush=True)


if __name__ == "__main__":
    main()
