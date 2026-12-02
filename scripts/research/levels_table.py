#!/usr/bin/env python3
"""Six-level decomposition as a measurement: apply the levels cumulatively to ONE instance, table out.

Levels (docs/DOMINANCE_PRUNING.md): (1) class proofs, (2) pattern libraries / alternatives,
(3) instance preprocessing, (4) coarse solve / Stage 1, (5) final CP-SAT, (6) check and learn.

Input: a JSON spec, a list of steps in the order they are applied. Each step is the model after
that step (an exported CpModelProto; a step that only changes the proto, such as a certified
makespan floor, names the previous model and the change):

    [{"level": 5, "step": "baseline: open model", "pb": "~/.../open.pb",
      "restrictions": [{"name": "energetic ASAP/ALAP", "class": "D", "why": "RB* (Z3)"}]},
     {"level": 3, "step": "+ certified LP floor", "pb": "~/.../open-all.pb", "lb": 53,
      "lb_source": "time-indexed LP, Farkas certificate at 52"},
     {"level": 4, "step": "Stage 1 plan fixed", "pending": "waiting for w2-endpoints (#320)"}]

For every step it records: variables, constraints by kind, intervals, the alternatives the model
offers per choice kind (choice literals counted by variable-name prefix), the lower bound, the
best incumbent, status, consumed deterministic time, deterministic time of the best incumbent
and of OPTIMAL (when reached), and the restrictions with their class: D (dominated, proved or
argued) or H (heuristic: "OPTIMAL" is then optimal for the restricted model only).

Every solve: the model's own hint, interleaved search with the production portfolio, the same
worker count and budget (floored at 10: smaller budgets are not comparable, WORKER_RULES).
A solve is a solver-slot (S) job: run in the background.

Run: uv run python -m scripts.research.levels_table SPEC.json --dtime 30 --workers 4 --out OUT.json [--md OUT.md]
     uv run python -m scripts.research.levels_table SPEC.json --info-only   (sizes only, no solve: no slot)
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import time
from pathlib import Path


def load(path):
    from ortools.sat import cp_model_pb2

    m = cp_model_pb2.CpModelProto()
    m.ParseFromString(Path(path).read_bytes())
    return m


def objective_var(m):
    """(var, coeff, offset) of a one-variable objective, else (None, None, None)."""
    obj = m.objective
    if len(obj.vars) == 1:
        return obj.vars[0], obj.coeffs[0], obj.offset
    return None, None, None


def with_lower_bound(m, lb):
    """Copy of m with the makespan (the one objective variable) raised to >= lb, a bound proved
    elsewhere (D only if that proof covers this model)."""
    from ortools.sat import cp_model_pb2

    if lb is None:
        return m
    var, coeff, off = objective_var(m)
    if var is None:
        sys.exit("objective is not a single variable")
    out = cp_model_pb2.CpModelProto()
    out.CopyFrom(m)
    dom = list(out.variables[var].domain)
    lo = max(dom[0], int(-(-(lb - off) // coeff)))
    del out.variables[var].domain[:]
    out.variables[var].domain.extend([lo, dom[-1]])
    return out


# Choice literals by name prefix (scheduler_rs model.rs). Each is one alternative offered beyond
# the default encoding of its op.
CHOICE_PREFIXES = {
    "shift_": "VALU op shiftable to 8 ALU lanes",
    "select_choice_": "SelectChoice (vselect / multiply-add)",
    "const_choice_": "binary ConstChoice (load / add_imm)",
    "const_choice_enc_": "N-way ConstChoice encoding literal",
    "cse_sub_active_": "CSE-shared SUB of a select group",
    "elim_vb": "eliminable vbroadcast",
}
MIN_BUDGET = 10.0


def model_size(m):
    kinds = collections.Counter(c.WhichOneof("constraint") for c in m.constraints)
    names = [v.name for v in m.variables]
    choices = collections.Counter()
    for n in names:
        for pre in sorted(CHOICE_PREFIXES, key=len, reverse=True):
            if n.startswith(pre) and re.fullmatch(re.escape(pre) + r"\d+(_\d+)?", n):
                choices[pre.rstrip("_")] += 1
                break
    bools = sum(1 for v in m.variables if list(v.domain) == [0, 1])
    # Total width of the integer domains: what domain reductions (ASAP/ALAP) remove.
    domain_width = sum(v.domain[-1] - v.domain[0] + 1 for v in m.variables if list(v.domain) != [0, 1])
    return {
        "variables": len(m.variables),
        "booleans": bools,
        "domain_width": domain_width,
        "constraints": len(m.constraints) - kinds.get("interval", 0),
        "intervals": kinds.get("interval", 0),
        "constraint_kinds": dict(sorted((k, v) for k, v in kinds.items() if k != "interval")),
        "choice_literals": dict(sorted(choices.items())),
        "hint_makespan": hint_makespan(m),
    }


def hint_makespan(m):
    var, coeff, off = objective_var(m)
    hint = dict(zip(m.solution_hint.vars, m.solution_hint.values))
    if var is None or var not in hint:
        return None
    return coeff * hint[var] + off


def solve(m, dtime, workers, wall, seed=0, params=None):
    from google.protobuf import text_format
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    model.Proto().parse_text_format(text_format.MessageToString(m))
    var, coeff, off = objective_var(m)
    s = cp_model.CpSolver()
    p = s.parameters
    p.max_deterministic_time = dtime
    p.max_time_in_seconds = wall
    p.num_workers = workers
    p.interleave_search = workers > 1
    p.random_seed = seed
    for k, v in (params or {}).items():
        setattr(p, k, v)
    # Bound events from the log (first one = the bound after presolve and the root LP).
    p.log_search_progress = True
    p.log_to_stdout = False
    log = []
    s.log_callback = log.append
    traj = []
    t0 = time.time()

    class CB(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            traj.append(
                {
                    "objective": self.objective_value,
                    "dtime": round(self.deterministic_time, 3),
                    "wall": round(time.time() - t0, 2),
                }
            )

    st = s.solve(model, CB())
    r = s.response_proto
    name = s.status_name(st)
    best = r.objective_value if name in ("OPTIMAL", "FEASIBLE") else None
    dtime_best = next((t["dtime"] for t in traj if best is not None and t["objective"] <= best), None)
    used = round(r.deterministic_time, 3)
    bound_events = []
    for line in log:
        mm = re.match(r"^#(Bound|Done|Model)\s+([\d.]+)s\s+best:(\S+)\s+next:\[(\S*?),", line)
        if mm and mm.group(1) == "Bound":
            bound_events.append((float(mm.group(2)), mm.group(4)))
    return {
        "status": name,
        "best": best,
        "first_bound": bound_events[0][1] if bound_events else None,
        "bound_events": bound_events[:20],
        "bound": r.best_objective_bound,
        "dtime_budget": dtime,
        "dtime_used": used,
        "dtime_to_best": dtime_best,
        "dtime_to_optimal": used if name == "OPTIMAL" else None,
        "wall": round(r.wall_time, 1),
        "workers": workers,
        "stopped_on": (
            "optimal"
            if name in ("OPTIMAL", "INFEASIBLE")
            else "dtime"
            if used >= dtime * 0.98
            else "wall-clock (not reproducible)"
        ),
        "incumbents": [(t["objective"], t["dtime"]) for t in traj],
    }


def run(spec, dtime, workers, wall, info_only, seeds=1, only=None):
    rows = []
    for step in spec:
        if only and not any(step["step"].startswith(f"{k}.") for k in only):
            continue
        row = {k: step.get(k) for k in ("level", "step", "restrictions", "note", "lb", "lb_source")}
        if step.get("pending"):
            row["pending"] = step["pending"]
            rows.append(row)
            print(f"[{step.get('level')}] {step['step']}: pending ({step['pending']})", flush=True)
            continue
        path = os.path.expandvars(os.path.expanduser(step["pb"]))
        m = with_lower_bound(load(path), step.get("lb"))
        row["pb"] = path
        row.update(model_size(m))
        if not info_only:
            runs = [solve(m, max(dtime, MIN_BUDGET), workers, wall, seed) for seed in range(seeds)]
            row.update(runs[0])
            if seeds > 1:
                bests = sorted(r["best"] for r in runs if r["best"] is not None)
                bounds = sorted(r["bound"] for r in runs)
                to_best = sorted(r["dtime_to_best"] for r in runs if r["dtime_to_best"] is not None)
                row["seeds"] = {
                    "n": seeds,
                    "best_min": bests[0] if bests else None,
                    "best_median": bests[len(bests) // 2] if bests else None,
                    "bests": bests,
                    "bound_max": bounds[-1],
                    "optimal": sum(r["status"] == "OPTIMAL" for r in runs),
                    "dtime_to_best_median": to_best[len(to_best) // 2] if to_best else None,
                    "runs": runs,
                }
        rows.append(row)
        print(
            f"[{step.get('level')}] {step['step']}: "
            + json.dumps(
                {
                    k: row.get(k)
                    for k in (
                        "variables",
                        "constraints",
                        "intervals",
                        "choice_literals",
                        "status",
                        "best",
                        "bound",
                        "dtime_used",
                        "dtime_to_best",
                        "dtime_to_optimal",
                    )
                }
            ),
            flush=True,
        )
    return rows


def markdown(rows):
    out = [
        "| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best | to OPTIMAL | restrictions |",
        "|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        restr = "; ".join(f"{x['name']} ({x['class']})" for x in r.get("restrictions") or [])
        if r.get("pending"):
            out.append(f"| {r['level']} | {r['step']} | | | | | | pending: {r['pending']} | | | | | | {restr} |")
            continue
        ch = ", ".join(f"{k} {v}" for k, v in (r.get("choice_literals") or {}).items())

        def f(x):
            return "" if x is None else (f"{x:g}" if isinstance(x, float) else str(x))

        sd = r.get("seeds")
        if sd:
            r = {
                **r,
                "best": f"min {sd['best_min']:g} / med {sd['best_median']:g} ({sd['n']} seeds)",
                "bound": sd["bound_max"],
                "dtime_to_best": sd["dtime_to_best_median"],
            }
        out.append(
            f"| {r['level']} | {r['step']} | {r['variables']} | {r['domain_width']} | {r['constraints']} | {r['intervals']} | {ch} | "
            f"{f(r.get('status'))} | {f(r.get('best'))} | {f(r.get('bound'))} | {f(r.get('dtime_used'))} | "
            f"{f(r.get('dtime_to_best'))} | {f(r.get('dtime_to_optimal'))} | {restr} |"
        )
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec")
    ap.add_argument("--dtime", type=float, default=30.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--wall", type=float, default=1800.0, help="wall-clock backstop (s)")
    ap.add_argument("--info-only", action="store_true", help="model sizes only, no solve")
    ap.add_argument("--out")
    ap.add_argument("--md")
    ap.add_argument(
        "--seeds", type=int, default=1, help="solves per step with random_seed 0..N-1 (min/median reported)"
    )
    ap.add_argument("--only", help="comma-separated step numbers to run (e.g. 3,6,7)")
    a = ap.parse_args(argv)
    spec = json.loads(Path(a.spec).read_text())
    rows = run(spec, a.dtime, a.workers, a.wall, a.info_only, a.seeds, a.only.split(",") if a.only else None)
    md = markdown(rows)
    print(md)
    if a.out:
        Path(a.out).write_text(json.dumps({"dtime": a.dtime, "workers": a.workers, "rows": rows}, indent=1))
    if a.md:
        Path(a.md).write_text(md + "\n")


if __name__ == "__main__":
    main()
