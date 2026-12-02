"""Variants of an exported model for proof-difficulty ablation (small shapes).

- ``sorted-lanes``: lane_0 <= ... <= lane_7 for every shiftable op's scalar alternative (D: removes
  only the 8! lane permutations; `--cpsat-lane-model sorted`, proofs in verification/lane_model.py;
  valid while no row ties a lane to a lane-specific producer, which tests/test_cpsat_lane_model.py
  checks for the real model).
- ``no-scratch``: drop the scratch cumulative (a RELAXATION: diagnosis only; its optimum is a bound,
  its schedules may be infeasible).
- ``fix-enc``: fix SelectChoice and shift literals to a given solution (a RESTRICTION: diagnosis
  only; tells whether the encoding choice is what makes the proof hard).
- ``merge-valu-alu``: one 60-slot cumulative for VALU (demand 8) and ALU (demand 1) instead of
  two (a RELAXATION: diagnosis only).
- ``lb=L``: makespan >= L (valid when L is a certified bound).
- ``ub=U``: makespan <= U, hint dropped: a feasibility probe; INFEASIBLE proves makespan >= U+1 for this model.

Usage: make_variant.py MODEL.pb OUT.pb --variants sorted-lanes,no-scratch [--solution SOL.json] [--lb L]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import (  # noqa: E402
    drop_named_constraints,
    index_ops,
    load_model,
    save_model,
    select_fma_literals,
    set_domain,
)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("out")
    ap.add_argument("--variants", default="")
    ap.add_argument("--solution")
    ap.add_argument("--lb", type=int)
    ap.add_argument(
        "--hint-from", help="replace the hint by a full solution (JSON list) of a model with the same variables"
    )
    ap.add_argument(
        "--order",
        help="comma-separated variable names v1,v2,...: add v1 <= v2 <= ... "
        "(a HEURISTIC restriction unless a symmetry proof covers it)",
    )
    ap.add_argument("--ub", type=int, help="makespan <= U (feasibility probe: INFEASIBLE proves makespan >= U+1)")
    a = ap.parse_args()
    m = load_model(a.model)
    ops, names = index_ops(m)
    vs = set(filter(None, a.variants.split(",")))
    notes = []
    if "sorted-lanes" in vs:
        n = 0
        for ov in ops.values():
            for x, y in zip(ov.lanes, ov.lanes[1:]):
                c = m.constraints.add()
                c.name = f"lane_sorted_{ov.idx}"
                c.linear.vars.extend([y, x])
                c.linear.coeffs.extend([1, -1])
                c.linear.domain.extend([0, 2**62])
                n += 1
        notes.append(f"{n} lane-order rows")
    if "no-scratch" in vs:
        notes.append(f"dropped {drop_named_constraints(m, ('cumul_scratch',))} scratch cumulative")
    if "no-capacity-load" in vs:
        # capacity_load is a redundant row; before #297 it over-counted constants that need no load
        # and could cut valid schedules. Neutralising it only removes that (possibly invalid) cut.
        notes.append(f"neutralised {drop_named_constraints(m, ('capacity_load',))} capacity_load row")
    if "no-group-sym" in vs:
        notes.append(f"neutralised {drop_named_constraints(m, ('group_sym_',))} checked group-symmetry rows")
    if "merge-valu-alu" in vs:
        # RELAXATION: one cumulative of capacity 6*8 + 12 = 60 lane-slots, a vector op demanding 8 and a
        # scalar lane 1, replaces the VALU and ALU cumulatives (every schedule of the model satisfies it).
        cs = {c.name: c for c in m.constraints if c.WhichOneof("constraint") == "cumulative"}
        cv, ca = cs["cumul_valu"].cumulative, cs["cumul_alu"].cumulative
        assert cv.capacity.offset == 6 and not cv.capacity.vars and ca.capacity.offset == 12
        ndrop = 0
        new = m.constraints.add()
        new.name = "merged_valu_alu"
        nc = new.cumulative
        nc.capacity.offset = 60
        for src, mult in ((cv, 8), (ca, 1)):
            for iv, dm in zip(src.intervals, src.demands):
                assert not dm.vars
                nc.intervals.append(iv)
                d = nc.demands.add()
                d.offset = dm.offset * mult
        ndrop = drop_named_constraints(m, ("cumul_valu", "cumul_alu"))
        notes.append(f"merged VALU+ALU cumulative ({len(nc.intervals)} intervals); dropped {ndrop}")
    if "fix-enc" in vs:
        with open(a.solution) as f:
            sol = json.load(f)
        n = 0
        for lit in select_fma_literals(m).values():
            v = lit if lit >= 0 else -lit - 1
            set_domain(m, v, sol[v], sol[v])
            n += 1
        for ov in ops.values():
            if ov.shift is not None:
                set_domain(m, ov.shift, sol[ov.shift], sol[ov.shift])
                n += 1
        # the solution becomes the hint
        del m.solution_hint.vars[:]
        del m.solution_hint.values[:]
        m.solution_hint.vars.extend(range(len(sol)))
        m.solution_hint.values.extend(sol)
        notes.append(f"fixed {n} encoding literals from {a.solution}")
    if a.lb is not None:
        d = m.variables[names["makespan"]].domain
        d[0] = max(d[0], a.lb)
        notes.append(f"makespan >= {a.lb}")
    if a.order:
        vv = [names[n] for n in a.order.split(",")]
        for x, y in zip(vv, vv[1:]):
            c = m.constraints.add()
            c.name = f"order_h_{x}_{y}"
            c.linear.vars.extend([y, x])
            c.linear.coeffs.extend([1, -1])
            c.linear.domain.extend([0, 2**62])
        notes.append(f"H: {len(vv) - 1} ordering rows {a.order}")
    if a.hint_from:
        with open(a.hint_from) as f:
            sol = json.load(f)
        vals = sol if isinstance(sol, list) else sol["values"]
        assert len(vals) == len(m.variables), "solution from a model with a different variable list"
        m.ClearField("solution_hint")
        m.solution_hint.vars.extend(range(len(vals)))
        m.solution_hint.values.extend(vals)
        notes.append(f"hint from {a.hint_from} (makespan {vals[names['makespan']]})")
    if a.ub is not None:
        d = m.variables[names["makespan"]].domain
        d[-1] = min(d[-1], a.ub)
        m.ClearField("solution_hint")
        m.ClearField("objective")
        notes.append(f"makespan <= {a.ub} (hint and objective dropped: pure feasibility)")
    save_model(m, a.out)
    print(f"wrote {a.out}: " + "; ".join(notes))


if __name__ == "__main__":
    main()
