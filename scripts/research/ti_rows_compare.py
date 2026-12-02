#!/usr/bin/env python3
"""Static floor vs time-indexed rows inside the model vs the time-indexed IP alone, on one instance.

Arms use the same deterministic budget and number of workers.
  static  the exported model with the certified LP floor as its makespan domain (``--lb``);
  rows    the exported model plus the time-indexed rows of ti_rows_in_model.py (horizon = the
          hint's makespan, so the hint stays feasible), WITHOUT the floor: does CP-SAT's own bound
          reach the certified one?
  rows+lb both;
  ti      the time-indexed integer program alone (time_indexed_bound.ip_solve, FMA latency).
For each: model size, first bound event (after presolve and the root LP), status, best, bound,
consumed dtime, dtime to best and to OPTIMAL. A solver-slot (S) job.

Run: uv run python -m scripts.research.ti_rows_compare MODEL.pb SCHED.json --lb L --dtime 30 --workers 4 --out OUT.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.levels_table import hint_makespan, load, model_size, solve, with_lower_bound  # noqa: E402
from scripts.research.solver_budget import run_status  # noqa: E402
from scripts.research.ti_rows_in_model import add_to_proto, build  # noqa: E402


def ti_only(d, horizon, dtime, workers, lb, wall):
    from scripts.research.time_indexed_bound import heads_tails, ip_solve, ops_with_alternatives

    ops = ops_with_alternatives(d, fma_latency=True)
    head, tail, _ = heads_tails(ops)
    r = ip_solve(ops, head, tail, horizon, dtime, workers, minimize=True, lb=lb, wall=wall)
    r.pop("schedule", None)
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("sched")
    ap.add_argument("--lb", type=int, required=True, help="certified time-indexed floor")
    ap.add_argument("--dtime", type=float, default=30.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--wall", type=float, default=3600.0, help="wall-clock backstop (s)")
    ap.add_argument("--arms", default="static,rows,rows+lb,ti")
    ap.add_argument("--param", action="append", default=[], help="SatParameters k=v for the CP-SAT arms")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    params = {}
    for kv in a.param:
        k, v = kv.split("=", 1)
        if k in {"max_deterministic_time", "max_time_in_seconds", "num_workers", "num_search_workers"}:
            ap.error("set a common --dtime, --wall, or --workers for the comparison")
        params[k] = (
            int(v) if v.lstrip("-").isdigit() else (v.lower() == "true" if v.lower() in ("true", "false") else v)
        )
    m = load(a.model)
    d = json.loads(Path(a.sched).read_text())
    H = int(hint_makespan(m))
    rows_model = None
    out = {
        "model": a.model,
        "lb": a.lb,
        "hint": H,
        "dtime": a.dtime,
        "workers": a.workers,
        "params": params,
        "arms": {},
    }
    for arm in a.arms.split(","):
        if arm in ("rows", "rows+lb") and rows_model is None:
            rows_model = add_to_proto(m, build(m, d, horizon=H))
        if arm == "static":
            mm = with_lower_bound(m, a.lb)
        elif arm == "rows":
            mm = rows_model
        elif arm == "rows+lb":
            mm = with_lower_bound(rows_model, a.lb)
        elif arm == "ti":
            r = ti_only(d, H, a.dtime, a.workers, a.lb, a.wall)
            out["arms"][arm] = r
            print(f"{arm}: {run_status(r)} {r}", flush=True)
            continue
        else:
            sys.exit(f"unknown arm {arm}")
        size = model_size(mm)
        r = solve(mm, a.dtime, a.workers, a.wall, params=params)
        r.update({k: size[k] for k in ("variables", "constraints", "intervals")})
        out["arms"][arm] = r
        print(
            f"{arm}: "
            + json.dumps(
                {
                    k: run_status(r) if k == "status" else r[k]
                    for k in (
                        "variables",
                        "constraints",
                        "first_bound",
                        "status",
                        "stopped_on",
                        "complete",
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
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
