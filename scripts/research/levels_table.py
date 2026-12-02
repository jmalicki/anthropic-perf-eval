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

Every solve: the model's own hint, OR-Tools' default portfolio in interleaved search, the same
worker count and budget (floored at 10: smaller budgets are not comparable, WORKER_RULES).
Runs stopped early are reported incomplete at consumed deterministic time and excluded from
seed comparisons. A solve is a solver-slot (S) job. --replay-dir saves the seed-0 incumbent and original model
for each solved step. Pass that step's directory to
CPSAT_REPLAY_DIR when rebuilding the generator with the same options. CP-SAT fixes all
variables to the saved assignment, then the normal lowering and validation path runs.

Run: uv run python -m scripts.research.levels_table SPEC.json --dtime 30 --workers 4 --out OUT.json [--md OUT.md]
     uv run python -m scripts.research.levels_table SPEC.json --info-only   (sizes only, no solve: no slot)
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.solver_budget import budget_stop, run_status  # noqa: E402


def load(path):
    return parse_model(Path(path).read_bytes())


def parse_model(raw):
    from ortools.sat import cp_model_pb2

    model = cp_model_pb2.CpModelProto()
    model.ParseFromString(raw)
    return model


def objective_var(m):
    """(var, coeff, offset) of a one-variable objective, else (None, None, None)."""
    obj = m.objective
    if len(obj.vars) == 1:
        return obj.vars[0], obj.coeffs[0], obj.offset
    return None, None, None


def with_lower_bound(m, lb):
    """Apply a makespan floor certified separately for this model."""
    from ortools.sat import cp_model_pb2

    if lb is None:
        return m
    var, coeff, off = objective_var(m)
    if var is None or var < 0 or coeff != 1 or off != 0 or m.objective.scaling_factor != 1:
        raise ValueError("makespan floor requires an unscaled, unshifted makespan objective")
    out = cp_model_pb2.CpModelProto()
    out.CopyFrom(m)
    domain = out.variables[var].domain
    restricted = [endpoint for lo, hi in zip(domain[::2], domain[1::2]) if hi >= lb for endpoint in (max(lo, lb), hi)]
    if not restricted:
        raise ValueError(f"makespan floor {lb} exceeds the model domain")
    domain[:] = restricted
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
    domain_width = sum(
        hi - lo + 1 for v in m.variables if list(v.domain) != [0, 1] for lo, hi in zip(v.domain[::2], v.domain[1::2])
    )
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


def certified_floor(step, model_hash):
    """Verify the pinned export and the checked relaxation certificate for this step."""
    floor = step.get("lb")
    if "certificate" not in step:
        return floor
    path = Path(os.path.expandvars(os.path.expanduser(step["certificate"])))
    if model_hash != step["pb_sha256"]:
        raise ValueError(f"{step['step']}: model SHA-256 differs from the pinned export")
    cert = json.loads(path.read_text())
    if not (
        isinstance(floor, int)
        and cert.get("lp_bound") == floor
        and cert.get("certificate_at") == floor - 1
        and (cert.get("certificate") or {}).get("valid") is True
        and cert.get("ssa_sha256") == step["graph_sha256"]
    ):
        raise ValueError(f"{step['step']}: certificate {path} does not verify the pinned floor and graph")
    return floor


def seed_summary(runs):
    complete = [run for run in runs if run["complete"]]
    bests = sorted(run["best"] for run in complete if run["best"] is not None)
    bounds = [run["bound"] for run in complete if run["bound"] is not None]
    to_best = [run["dtime_to_best"] for run in complete if run["dtime_to_best"] is not None]
    used = [run["dtime_used"] for run in complete]
    to_optimal = [run["dtime_to_optimal"] for run in complete if run["dtime_to_optimal"] is not None]
    return {
        "n": len(runs),
        "complete": len(complete),
        "best_min": bests[0] if bests else None,
        "best_median": statistics.median(bests) if bests else None,
        "bests": bests,
        "bound_max": max(bounds, default=None),
        "optimal": len(to_optimal),
        "dtime_used_median": statistics.median(used) if used else None,
        "dtime_to_best_median": statistics.median(to_best) if to_best else None,
        "dtime_to_optimal_median": statistics.median(to_optimal) if to_optimal else None,
        "runs": runs,
    }


def solve(m, dtime, workers, wall, seed=0, params=None, *, save_solution=None):
    from google.protobuf import text_format
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    model.Proto().parse_text_format(text_format.MessageToString(m))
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

    class CB(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            traj.append(
                {
                    "objective": self.objective_value,
                    "dtime": round(self.deterministic_time, 3),
                }
            )

    st = s.solve(model, CB())
    r = s.response_proto
    name = s.status_name(st)
    best = r.objective_value if name in ("OPTIMAL", "FEASIBLE") else None
    dtime_best = next((t["dtime"] for t in traj if best is not None and t["objective"] <= best), None)
    if save_solution is not None and best is not None:
        save_solution.write_text(json.dumps(list(r.solution)) + "\n")
    used = r.deterministic_time
    stopped_on = budget_stop(name, r.deterministic_time, p.max_deterministic_time, r.wall_time, p.max_time_in_seconds)
    bound_events = []
    for line in log:
        mm = re.match(r"^#Bound\s+[\d.]+s\s+best:\S+\s+next:\[(\S*?),", line)
        if mm:
            bound_events.append(mm.group(1))
    return {
        "status": name,
        "best": best,
        "first_bound": bound_events[0] if bound_events else None,
        "bound_events": bound_events[:20],
        "bound": r.best_objective_bound,
        "dtime_budget": p.max_deterministic_time,
        "dtime_used": used,
        "dtime_to_best": dtime_best,
        "dtime_to_optimal": used if name == "OPTIMAL" else None,
        "workers": p.num_workers,
        "seed": p.random_seed,
        "stopped_on": stopped_on,
        "complete": stopped_on in ("proof", "dtime"),
        "incumbents": [(t["objective"], t["dtime"]) for t in traj],
    }


def run(spec, dtime, workers, wall, info_only, seeds=1, only=None, *, replay_dir=None):
    rows = []
    for step in spec:
        if only and not any(step["step"].startswith(f"{k}.") for k in only):
            continue
        row = {k: step.get(k) for k in ("level", "step", "restrictions", "note", "lb", "lb_source")}
        if reason := step.get("not_applicable"):
            row["note"] = reason
            row["status"] = "N/A"
            rows.append(row)
            print(f"[{step.get('level')}] {step['step']}: N/A ({reason})", flush=True)
            continue
        if step.get("pending"):
            row["pending"] = step["pending"]
            rows.append(row)
            print(f"[{step.get('level')}] {step['step']}: pending ({step['pending']})", flush=True)
            continue
        path = Path(os.path.expandvars(os.path.expanduser(step["pb"])))
        raw_model = path.read_bytes()
        row["pb"] = str(path)
        row["pb_sha256"] = hashlib.sha256(raw_model).hexdigest()
        m = with_lower_bound(parse_model(raw_model), certified_floor(step, row["pb_sha256"]))
        row.update(model_size(m))
        if not info_only:
            save_solution = None
            if replay_dir is not None:
                target = replay_dir / step["step"].split(".", 1)[0]
                target.mkdir(parents=True, exist_ok=False)
                (target / "model.pb").write_bytes(raw_model)
                save_solution = target / "solution.json"
            budget = max(dtime, MIN_BUDGET)
            runs = [solve(m, budget, workers, wall, save_solution=save_solution)]
            runs.extend(solve(m, budget, workers, wall, seed) for seed in range(1, seeds))
            row.update(runs[0])
            if seeds > 1:
                row["seeds"] = seed_summary(runs)
        rows.append(row)
        print(
            f"[{step.get('level')}] {step['step']}: "
            + json.dumps(
                {
                    k: run_status(row) if k == "status" else row.get(k)
                    for k in (
                        "variables",
                        "constraints",
                        "intervals",
                        "choice_literals",
                        "status",
                        "complete",
                        "stopped_on",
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
        "| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best (dtime) | to OPTIMAL (dtime) | restrictions |",
        "|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        restr = "<br>".join(f"{x['name']} ({x['class']})" for x in r.get("restrictions") or [])
        if r.get("pending") or r.get("status") == "N/A":
            status = f"pending ({r['pending']})" if r.get("pending") else f"N/A ({r['note']})"
            out.append(f"| {r['level']} | {r['step']} | | | | | | {status} | | | | | | {restr} |")
            continue
        ch = ", ".join(f"{k} {v}" for k, v in (r.get("choice_literals") or {}).items())

        def f(x):
            return "" if x is None else (f"{x:g}" if isinstance(x, float) else str(x))

        status = run_status(r)
        sd = r.get("seeds")
        if sd:
            incomplete = [run_status(run) for run in sd["runs"] if not run["complete"]]
            status = f"{sd['complete']}/{sd['n']} complete, {sd['optimal']} OPTIMAL"
            if incomplete:
                status += "<br>" + "<br>".join(incomplete)
            best = (
                f"min {sd['best_min']:g} / med {sd['best_median']:g}" if sd["best_min"] is not None else "no incumbent"
            )
            r = {
                **r,
                "best": best,
                "bound": sd["bound_max"],
                "dtime_used": sd["dtime_used_median"],
                "dtime_to_best": sd["dtime_to_best_median"],
                "dtime_to_optimal": sd["dtime_to_optimal_median"],
            }
        out.append(
            f"| {r['level']} | {r['step']} | {r['variables']} | {r['domain_width']} | {r['constraints']} | {r['intervals']} | {ch} | "
            f"{status} | {f(r.get('best'))} | {f(r.get('bound'))} | {f(r.get('dtime_used'))} | "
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
    ap.add_argument("--replay-dir", type=Path, help="save seed-0 assignments and their original model")
    ap.add_argument(
        "--seeds", type=int, default=1, help="solves per step with random_seed 0..N-1 (min/median reported)"
    )
    ap.add_argument("--only", help="comma-separated step numbers to run (e.g. 3,6,7)")
    a = ap.parse_args(argv)
    if not (a.seeds >= 1 and a.workers >= 1 and a.dtime > 0 and a.wall > 0):
        ap.error("--seeds, --workers, --dtime and --wall must be positive")
    spec = json.loads(Path(a.spec).read_text())
    rows = run(
        spec,
        a.dtime,
        a.workers,
        a.wall,
        a.info_only,
        a.seeds,
        a.only.split(",") if a.only else None,
        replay_dir=a.replay_dir,
    )
    md = markdown(rows)
    print(md)
    if a.out:
        Path(a.out).write_text(
            json.dumps({"dtime": max(a.dtime, MIN_BUDGET), "workers": a.workers, "rows": rows}, indent=1)
        )
    if a.md:
        Path(a.md).write_text(md + "\n")


if __name__ == "__main__":
    main()
