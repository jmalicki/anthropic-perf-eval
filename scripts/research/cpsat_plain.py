"""Plain CP-SAT on an exported model, with named parameter presets; records the incumbent trajectory.

Presets (all with the model's own hint; budgets are deterministic time):
- ``prod``: interleave_search, the production portfolio (what scheduler_rs runs);
- ``no-lp``: interleave_search without the LP-heavy full-problem workers that spend their first
  task replaying the hint at 16 rounds (docs/CPSAT_FEATURE_SURVEY.md item 1);
- ``lns-only``: interleave_search, every full-problem worker ignored except the violation local
  search, so the batches are LNS calls (item 2 of the survey, the flag form);
- ``direct-fixed``: single-worker fixed search with zero probing budgets.
- ``portfolio``: non-interleaved parallel portfolio (NOT reproducible; report spread).

``--drop-prefix sym_ord,sym_lex`` removes the declared symmetry rows (heuristic, BUGS.md).

Usage:
  uv run python scripts/research/cpsat_plain.py MODEL.pb --preset no-lp --dtime 20 --workers 4 \
      [--drop-prefix sym_ord,sym_lex] [--report out.json] [--save-solution sol.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import drop_named_constraints, index_ops, load_model, to_solver_model  # noqa: E402
from solver_budget import budget_stop  # noqa: E402

LP_WORKERS = ["default_lp", "fixed", "max_lp", "max_lp_sym", "pseudo_costs", "quick_restart", "reduced_costs"]
FULL_WORKERS = LP_WORKERS + ["core", "no_lp", "quick_restart_no_lp"]

PRESETS = {
    "prod": dict(interleave_search=True),
    "no-lp": dict(interleave_search=True, ignore_subsolvers=LP_WORKERS),
    "lns-only": dict(interleave_search=True, ignore_subsolvers=FULL_WORKERS),
    "direct-fixed": dict(
        interleave_search=False,
        cp_model_probing_level=0,
        probing_deterministic_time_limit=0.0,
        inprocessing_probing_dtime=0.0,
    ),
    "portfolio": dict(interleave_search=False),
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("--preset", choices=sorted(PRESETS), default="prod")
    ap.add_argument("--dtime", type=float, default=20.0)
    ap.add_argument("--wall", type=float, default=3600.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--probing-level", type=int, choices=range(4), help="override CP-SAT presolve probing")
    ap.add_argument("--fixed-search", action="store_true", help="use the exported decision strategy for fixed search")
    ap.add_argument("--drop-prefix", default="")
    ap.add_argument("--no-hint", action="store_true")
    ap.add_argument("--lb", type=int, help="raise the makespan domain's lower bound (valid bound only)")
    ap.add_argument(
        "--complete-hint",
        action="store_true",
        help="first complete a partial hint (fix hinted primary values, solve the rest)",
    )
    ap.add_argument("--complete-dtime", type=float, default=20.0)
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--report")
    ap.add_argument("--save-solution")
    a = ap.parse_args()
    if a.preset == "direct-fixed" and a.workers != 1:
        ap.error("direct-fixed requires one worker")

    from ortools.sat.python import cp_model

    m = load_model(a.model)
    ops, names = index_ops(m)
    dropped = drop_named_constraints(m, tuple(a.drop_prefix.split(","))) if a.drop_prefix else 0
    hint = dict(zip(m.solution_hint.vars, m.solution_hint.values))
    hint_ms = hint.get(names["makespan"])
    if a.lb is not None:
        # a valid lower bound (e.g. cpsat-bench/<inst>/ti_lp.json; D: proved by the LP)
        d = m.variables[names["makespan"]].domain
        d[0] = max(d[0], a.lb)
    if a.no_hint:
        m.ClearField("solution_hint")
    completion = None
    if a.complete_hint:
        # complete a partial hint: fix the hinted primary values, solve for the rest (1 worker)
        from cpsat_proto_ops import set_domain, solve as solve_proto

        f = type(m)()
        f.CopyFrom(m)
        for ov in ops.values():
            for v in ov.primary():
                if v in hint:
                    set_domain(f, v, hint[v], hint[v])
        st0, _, _, r0, _ = solve_proto(f, dtime=a.complete_dtime, workers=1, wall=a.wall)
        completion = dict(status=st0, dtime=round(r0.deterministic_time, 2), wall=round(r0.wall_time, 1))
        print("hint completion:", completion, flush=True)
        if st0 in ("OPTIMAL", "FEASIBLE"):
            del m.solution_hint.vars[:]
            del m.solution_hint.values[:]
            m.solution_hint.vars.extend(range(len(m.variables)))
            m.solution_hint.values.extend(list(r0.solution))
    cm = to_solver_model(m)
    s = cp_model.CpSolver()
    p = s.parameters
    p.max_deterministic_time = a.dtime
    p.max_time_in_seconds = a.wall
    p.num_workers = a.workers
    p.random_seed = a.seed
    if a.probing_level is not None:
        p.cp_model_probing_level = a.probing_level
    fixed_search = a.fixed_search or a.preset == "direct-fixed"
    if fixed_search:
        p.search_branching = cp_model.FIXED_SEARCH
    p.log_search_progress = a.log
    for k, v in PRESETS[a.preset].items():
        if isinstance(v, list):
            getattr(p, k).extend(v)
        else:
            setattr(p, k, v)

    traj = []
    t0 = time.time()

    class CB(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            traj.append(
                dict(
                    makespan=int(self.value(cm.get_int_var_from_proto_index(names["makespan"]))),
                    wall=round(time.time() - t0, 2),
                    dtime=self.deterministic_time,
                    bound=self.best_objective_bound,
                )
            )

    st = s.solve(cm, CB())
    r = s.response_proto
    name = s.status_name(st)
    ms = r.solution[names["makespan"]] if name in ("OPTIMAL", "FEASIBLE") else None
    stop = budget_stop(name, r.deterministic_time, a.dtime, r.wall_time, a.wall)
    out = dict(
        model=a.model,
        preset=a.preset,
        workers=a.workers,
        seed=a.seed,
        probing_level=p.cp_model_probing_level,
        dtime_budget=a.dtime,
        dropped_rows=dropped,
        lb=a.lb,
        hint_makespan=hint_ms,
        hint_completion=completion,
        status=name,
        makespan=ms,
        bound=r.best_objective_bound,
        dtime=r.deterministic_time,
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        wall=round(r.wall_time, 1),
        stopped_on="optimal" if stop == "proof" else stop,
        complete=stop in ("proof", "dtime"),
        trajectory=traj,
    )
    if fixed_search:
        out["search_branching"] = "fixed"
    print(json.dumps({k: v for k, v in out.items() if k != "trajectory"}))
    print("incumbents:", [(t["makespan"], t["dtime"]) for t in traj])
    if a.report:
        with open(a.report, "w") as f:
            json.dump(out, f, indent=1)
    if a.save_solution and ms is not None:
        with open(a.save_solution, "w") as f:
            json.dump(list(r.solution), f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
