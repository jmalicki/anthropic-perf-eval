#!/usr/bin/env python3
"""Diagnose the CP-SAT lower bound on exported scheduling models (docs/research/cpsat-bound-diagnosis.md).

Works on ``CpModelProto`` files exported by the scheduler (``CPSAT_EXPORT_MODEL``; the benchmark
set is made by ``scripts/research/cpsat_bench_export.sh``). Needs only pip OR-Tools, no Rust build.
Every solve uses a deterministic-time budget, so a command gives the same numbers on a loaded
machine; the wall-clock limit is a backstop only.

Subcommands
-----------
``info PB``
    Size, objective, the makespan variable, cumulatives (capacity, intervals, optional
    intervals), hint makespan.
``trace PB --dtime D [--workers N] [--param k=v ...]``
    One solve; prints status, incumbent, bound, and the bound/incumbent events of the solver log
    with the subsolver that produced each. ``--dtime 1,5,20`` runs one solve per budget.
``ablate PB --dtime D --drop FAMILY[,FAMILY]``
    The same solve with constraint families removed (each removal is a relaxation, so the bound
    of the ablated model is a bound for the original only if it is <= the original's): shows
    which families carry the bound. Families: see ``FAMILIES``.
``horizon PB --makespan H --dtime D``
    Fixed-horizon feasibility (no objective, makespan <= H): the reproducible destructive
    lower bound of docs/research/cpsat_9_15_internals.md section 4.3. INFEASIBLE proves the
    makespan > H for this model.

The model's bound is a bound for the MODEL: with the greedy ALAP cap or declared symmetry rows
in it (the ``restricted`` export), it is not a bound for the emission.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

FAMILIES = {
    # name: predicate(constraint proto, model) -> bool
    "scratch": "cumulative whose capacity is the scratch budget (largest capacity)",
    "capacity_rows": "linear rows with more than 50 terms that are not the objective link (redundant capacity rows)",
    "flow_cumulative": "capacity-1 cumulative (duplicates the flow no_overlap)",
    "no_overlap": "no_overlap constraints",
    "lin_max": "lin_max rows (completion / makespan hub)",
    "enforced_linear2": "two-variable linear rows with enforcement literals (conditional precedences)",
}


def load(path):
    from ortools.sat import cp_model_pb2

    m = cp_model_pb2.CpModelProto()
    m.ParseFromString(Path(path).read_bytes())
    return m


def objective_var(m):
    obj = m.objective
    if len(obj.vars) == 1:
        return obj.vars[0], obj.coeffs[0], obj.offset
    return None, None, None


def hint_value(m, var):
    for v, x in zip(m.solution_hint.vars, m.solution_hint.values):
        if v == var:
            return x
    return None


def cumulatives(m):
    out = []
    for i, c in enumerate(m.constraints):
        if c.WhichOneof("constraint") == "cumulative":
            cap = c.cumulative.capacity
            capv = cap.offset if not cap.vars else None
            n_opt = sum(1 for k in c.cumulative.intervals if len(m.constraints[k].enforcement_literal) > 0)
            out.append({"index": i, "capacity": capv, "intervals": len(c.cumulative.intervals), "optional": n_opt})
    return out


def info(m):
    kinds = Counter(c.WhichOneof("constraint") for c in m.constraints)
    var, coeff, off = objective_var(m)
    res = {
        "variables": len(m.variables),
        "constraints": dict(kinds),
        "objective_terms": len(m.objective.vars),
        "hint_vars": len(m.solution_hint.vars),
        "cumulatives": cumulatives(m),
    }
    if var is not None:
        res["objective_var"] = var
        res["objective_var_domain"] = list(m.variables[var].domain)
        res["hint_objective_var"] = hint_value(m, var)
    return res


def family_of(m, c, scratch_index):
    kind = c.WhichOneof("constraint")
    if kind == "cumulative":
        cap = c.cumulative.capacity
        if not cap.vars and cap.offset == 1:
            return "flow_cumulative"
        return None
    if kind == "no_overlap":
        return "no_overlap"
    if kind == "lin_max":
        return "lin_max"
    if kind == "linear":
        n = len(c.linear.vars)
        if n > 50:
            return "capacity_rows"
        if n == 2 and len(c.enforcement_literal) > 0:
            return "enforced_linear2"
    return None


def drop_families(m, families):
    """Copy of m without the constraints of the named families (intervals kept)."""
    from ortools.sat import cp_model_pb2

    cums = cumulatives(m)
    scratch_index = max(cums, key=lambda c: c["capacity"] or 0)["index"] if cums else None
    out = cp_model_pb2.CpModelProto()
    out.CopyFrom(m)
    keep = []
    dropped = Counter()
    for i, c in enumerate(m.constraints):
        fam = "scratch" if i == scratch_index else family_of(m, c, scratch_index)
        if fam in families:
            # Replace by an empty constraint so interval indices stay valid.
            keep.append(cp_model_pb2.ConstraintProto())
            dropped[fam] += 1
        else:
            keep.append(c)
    del out.constraints[:]
    out.constraints.extend(keep)
    return out, dict(dropped)


EVENT = re.compile(r"^#(\w+)\s+([\d.]+)s\s+best:(\S+)\s+next:\[(\S*?),(\S*?)\]\s+(\S+)")


def solve(m, dtime, workers=4, params=(), wall=900.0, quiet=True):
    from ortools.sat.python import cp_model

    from google.protobuf import text_format

    model = cp_model.CpModel()
    # OR-Tools 9.15's Python CpModel wraps its own proto type: load through text format.
    model.Proto().parse_text_format(text_format.MessageToString(m))
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.max_deterministic_time = dtime
    p.max_time_in_seconds = wall
    p.num_workers = workers
    p.interleave_search = workers > 1
    p.log_search_progress = True
    p.log_to_stdout = False
    for item in params:
        key, _, value = item.partition("=")
        field = p.DESCRIPTOR.fields_by_name[key]
        if field.label == field.LABEL_REPEATED:
            getattr(p, key).extend(value.split(","))
        elif field.type == field.TYPE_BOOL:
            setattr(p, key, value.lower() in ("1", "true", "yes"))
        elif field.type in (field.TYPE_DOUBLE, field.TYPE_FLOAT):
            setattr(p, key, float(value))
        elif field.type == field.TYPE_STRING:
            setattr(p, key, value)
        else:
            setattr(p, key, int(value))
    lines = []
    solver.log_callback = lines.append
    t0 = time.perf_counter()
    status = solver.Solve(model)
    wall_s = time.perf_counter() - t0
    events = []
    for line in lines:
        mm = EVENT.match(line)
        if mm:
            events.append({"kind": mm.group(1), "wall": float(mm.group(2)), "best": mm.group(3),
                           "lb": mm.group(4), "ub": mm.group(5), "by": mm.group(6)})
    try:
        det = round(solver.ResponseProto().deterministic_time, 3)
    except Exception:  # noqa: BLE001 - older wrappers
        det = None
    has_obj = len(m.objective.vars) > 0
    var, coeff, off = objective_var(m)
    res = {
        "status": solver.StatusName(status),
        "objective": solver.ObjectiveValue() if has_obj and status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        "bound": solver.BestObjectiveBound() if has_obj else None,
        "deterministic_time": det,
        "wall": round(wall_s, 2),
        "events": events,
    }
    if not quiet:
        res["log"] = lines
    return res


def cmd_info(a):
    m = load(a.model)
    print(json.dumps(info(m), indent=1))


def with_lower_bound(m, lb):
    """Copy of m with the makespan variable's domain raised to >= lb (a valid bound proved
    elsewhere, e.g. the time-indexed relaxation). The objective must be one variable."""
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


def cmd_trace(a):
    m = with_lower_bound(load(a.model), a.lb)
    out = []
    for d in [float(x) for x in a.dtime.split(",")]:
        r = solve(m, d, a.workers, a.param, a.wall, quiet=not a.log)
        r["dtime_budget"] = d
        r["workers"] = a.workers
        r["params"] = a.param
        bound_events = [e for e in r["events"] if e["kind"] == "Bound"]
        print(f"dtime {d}: {r['status']} incumbent {r['objective']} bound {r['bound']} "
              f"(used {r['deterministic_time']}, wall {r['wall']} s); bound raised by "
              f"{Counter(e['by'] for e in bound_events).most_common()}", flush=True)
        if a.log:
            print("\n".join(r.pop("log")))
        out.append(r)
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


def cmd_ablate(a):
    m = with_lower_bound(load(a.model), a.lb)
    out = []
    for spec in a.drop:
        fams = set(spec.split(",")) if spec != "none" else set()
        mm, dropped = drop_families(m, fams)
        r = solve(mm, a.dtime, a.workers, a.param, a.wall)
        r.pop("events")
        r.update(dropped=dropped, drop=spec)
        print(json.dumps(r), flush=True)
        out.append(r)
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


def cmd_horizon(a):
    from ortools.sat import cp_model_pb2

    m = load(a.model)
    var, coeff, off = objective_var(m)
    if var is None:
        sys.exit("model objective is not a single variable (export with --cpsat-objective makespan)")
    out = []
    for h in [int(x) for x in a.makespan.split(",")]:
        mm = cp_model_pb2.CpModelProto()
        mm.CopyFrom(m)
        mm.ClearField("objective")
        mm.ClearField("solution_hint")
        lo = mm.variables[var].domain[0]
        del mm.variables[var].domain[:]
        # objective = coeff * var + offset <= h
        hi = int((h - off) // coeff)
        mm.variables[var].domain.extend([lo, hi])
        r = solve(mm, a.dtime, a.workers, a.param, a.wall)
        r.pop("events")
        r["makespan_le"] = h
        print(json.dumps(r), flush=True)
        out.append(r)
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(s):
        s.add_argument("model")
        s.add_argument("--workers", type=int, default=4)
        s.add_argument("--param", action="append", default=[], help="SatParameters field=value")
        s.add_argument("--wall", type=float, default=1800.0, help="wall-clock backstop (s)")
        s.add_argument("--json")
        s.add_argument("--lb", type=int, help="raise the makespan domain to >= LB (a bound proved elsewhere)")

    s = sub.add_parser("info")
    s.add_argument("model")
    s.set_defaults(func=cmd_info)
    s = sub.add_parser("trace")
    common(s)
    s.add_argument("--dtime", default="5")
    s.add_argument("--log", action="store_true")
    s.set_defaults(func=cmd_trace)
    s = sub.add_parser("ablate")
    common(s)
    s.add_argument("--dtime", type=float, default=5)
    s.add_argument("--drop", action="append", required=True, help="family list, or 'none' for the control")
    s.set_defaults(func=cmd_ablate)
    s = sub.add_parser("horizon")
    common(s)
    s.add_argument("--dtime", type=float, default=5)
    s.add_argument("--makespan", required=True, help="comma-separated horizons")
    s.set_defaults(func=cmd_horizon)
    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
