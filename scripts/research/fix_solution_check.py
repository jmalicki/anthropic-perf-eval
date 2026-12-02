"""Superset / feasibility check: fix a solution's primary values (issue cycles, shift literals, lane
cycles, select literals) in another model with the same variable list, and let CP-SAT complete the
rest. FEASIBLE/OPTIMAL = the schedule is a schedule of that model; INFEASIBLE = it is not.

Usage: fix_solution_check.py MODEL.pb SOL.json [--dtime 10]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, select_fma_literals, set_domain, solve  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("solution")
    ap.add_argument("--dtime", type=float, default=10.0)
    a = ap.parse_args()
    m = load_model(a.model)
    ops, names = index_ops(m)
    with open(a.solution) as f:
        sol = json.load(f)
    vals = sol if isinstance(sol, list) else sol["values"]
    fixed = 0
    prim = [v for ov in ops.values() for v in ov.primary()] + [x if x >= 0 else -x - 1 for x in select_fma_literals(m).values()]
    for v in prim:
        set_domain(m, v, vals[v], vals[v])
        fixed += 1
    m.ClearField("solution_hint")
    r = solve(m, dtime=a.dtime, workers=1)
    print(json.dumps(dict(fixed=fixed, makespan_in_solution=vals[names["makespan"]], status=r[0], objective=r[1])))


if __name__ == "__main__":
    main()
