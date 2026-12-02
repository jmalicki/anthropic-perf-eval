"""Superset / feasibility check: put a schedule into a model with the same variables and let CP-SAT
complete the rest.

SOLUTION is either a full value list (JSON list, or {"values": [...]}) from a model with the same
variables, or a partial assignment {"assign": {"<var name>": value, ...}} (e.g. mapped from a
relaxation's schedule).

Modes:
- ``all``: fix every primary value given (issue cycles, shift literals, lane cycles, select and
  const-choice literals). FEASIBLE/OPTIMAL = the schedule is a schedule of the model.
- ``choices``: fix only the encoding literals (shift, select, const choice); cycles are free.
- ``hint``: fix nothing; the values become the solution hint (budget --dtime, --workers).

``--drop PREFIX,...`` neutralises constraint families by name prefix (relaxation: diagnosis only),
to name the family that rejects a schedule when ``all`` is INFEASIBLE.

Usage: fix_solution_check.py MODEL.pb SOLUTION.json [--mode all|choices|hint] [--dtime 10]
       [--workers 1] [--drop cumul_scratch]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import (  # noqa: E402
    drop_named_constraints,
    index_ops,
    load_model,
    select_fma_literals,
    set_domain,
    solve,
)

_CHOICE = re.compile(r"^(shift_\d+|select_choice_\d+|const_choice_\d+|const_choice_enc_\d+_\d+)$")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("solution")
    ap.add_argument("--mode", choices=("all", "choices", "hint"), default="all")
    ap.add_argument("--dtime", type=float, default=10.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--drop", default="")
    a = ap.parse_args()
    m = load_model(a.model)
    ops, names = index_ops(m)
    with open(a.solution) as f:
        sol = json.load(f)
    if isinstance(sol, dict) and "assign" in sol:
        assign = {names[k]: int(v) for k, v in sol["assign"].items()}
    else:
        vals = sol if isinstance(sol, list) else sol["values"]
        prim = [v for ov in ops.values() for v in ov.primary()]
        prim += [x if x >= 0 else -x - 1 for x in select_fma_literals(m).values()]
        prim += [i for i, v in enumerate(m.variables) if v.name.startswith("const_choice")]
        assign = {v: vals[v] for v in prim}
    dropped = drop_named_constraints(m, tuple(filter(None, a.drop.split(",")))) if a.drop else 0
    fixed = 0
    m.ClearField("solution_hint")
    if a.mode == "hint":
        m.solution_hint.vars.extend(assign.keys())
        m.solution_hint.values.extend(assign.values())
    else:
        for v, x in assign.items():
            if a.mode == "choices" and not _CHOICE.match(m.variables[v].name):
                continue
            set_domain(m, v, x, x)
            fixed += 1
    r = solve(m, dtime=a.dtime, workers=a.workers)
    out = dict(
        mode=a.mode,
        given=len(assign),
        fixed=fixed,
        dropped=dropped,
        makespan_given=assign.get(names["makespan"]),
        status=r[0],
        objective=r[1],
        bound=r[2],
        dtime=round(r[3].deterministic_time, 2),
    )
    print(json.dumps(out))


if __name__ == "__main__":
    main()
