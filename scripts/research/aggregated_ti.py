#!/usr/bin/env python3
"""Group-aggregated time-indexed relaxation (docs/research/cpsat-bound-diagnosis.md).

The time-indexed relaxation of scripts/research/time_indexed_bound.py has one variable per op,
encoding and cycle. A batch of G identical groups makes its integer program G!-fold symmetric,
which is why CP-SAT cannot close it at r3b64 / r4b64 even with the LP bound at the root. This
script aggregates ops into classes and counts how many lanes of each class are issued by each
cycle, which removes that symmetry without weakening the integer program.

Classes: the coarsest equitable partition (1-WL colour refinement) of the dependency graph,
starting from (encodings, head, tail). Every member of class K then has the same number d(K,P,l)
of predecessors in class P at latency l, and every member of P the same number e(P,K,l) of
successors in K at latency l.

Relaxation (lanes as units, as in the per-op integer program; an op not split over lanes
counts 8 lanes at once). Y[K,t] = lanes of class K issued by cycle t, in [0, 8|K|].
    edge rows     d(K,P,l) * Y[K,t] <= e(P,K,l) * Y[P,t-l]        for every t
    capacity      per engine and cycle, as in the per-op model
    completion    Y[K, H-1-tail(K)] = 8|K|

Validity (every schedule of the per-op relaxation, hence of the CP-SAT model, gives a point):
count pairs (lane j of a K member issued by t, edge to a P predecessor). There are
d * Y[K,t] of them; each has its P member's lane j issued by t - l, and each P lane issued by
t - l is in at most e such pairs, so d * Y[K,t] <= e * Y[P,t-l]. Capacity and completion are
sums of the per-op rows.

Strength (argument, not machine-checked): when the classes are the orbits of isomorphic groups
and d = e = 1, any integer point is a schedule of the per-op relaxation: give the i-th issued
lane of each class to unit i (sorted, first-in first-out); for an edge, the i-th earliest
consumer lane is at least l after the i-th earliest producer lane (sorting preserves a
matched lower bound). So the aggregated integer optimum equals the per-op one there, with no
group symmetry left. Where d or e > 1 the aggregated rows can be weaker; the script reports
how many edge classes have d or e > 1.

The bound is for the ops of THIS emission, never for the problem.

Run: uv run python -m scripts.research.aggregated_ti greedy.json --lp [--start H]
     uv run python -m scripts.research.aggregated_ti greedy.json --decide H --dtime 30 --workers 4  (solver slot S)
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.time_indexed_bound import CAP, heads_tails, ops_with_alternatives  # noqa: E402


def _alt_key(alts):
    return tuple(sorted(tuple(sorted(a.items())) for a in alts))


def equitable_partition(ops, head, tail):
    """Colour refinement: op id -> class index. Initial colour (encodings, head, tail)."""
    deps = {i: dl for i, dl, _ in ops}
    succ = collections.defaultdict(list)
    for i, dl, _ in ops:
        for p, lat in dl:
            succ[p].append((i, lat))
    raw = {i: (_alt_key(alts), head[i], tail[i]) for i, _, alts in ops}
    ids = {k: n for n, k in enumerate(sorted(set(raw.values())))}
    color = {i: ids[k] for i, k in raw.items()}
    n_classes = len(ids)
    while True:
        raw = {
            i: (
                color[i],
                tuple(sorted((color[p], lat) for p, lat in deps[i])),
                tuple(sorted((color[s], lat) for s, lat in succ[i])),
            )
            for i in color
        }
        ids = {k: n for n, k in enumerate(sorted(set(raw.values())))}
        color = {i: ids[k] for i, k in raw.items()}
        if len(ids) == n_classes:
            return color
        n_classes = len(ids)


def group_partition(d, ops):
    """Op id -> class: corresponding ops of the batch's groups share a class, other ops are
    singletons. Groups as in the wavefront priority (scheduler_rs ssa_greedy/wavefront.rs): an op
    that reaches more final stores than the median op is shared, groups are the connected
    components of the rest. Ops of each group are aligned with group 0 on their (opcode, engine,
    encodings) sequence in emission order; an op without a counterpart is a singleton."""
    import difflib
    import statistics

    ssa = {o["id"]: o for o in d["ssa_ops"]}
    alts = {i: a for i, _, a in ops}
    deps = {i: dl for i, dl, _ in ops}
    succ = collections.defaultdict(list)
    for i, dl, _ in ops:
        for p, _ in dl:
            succ[p].append(i)
    _, _, order = heads_tails(ops)
    stores = {i for i in deps if ssa[i]["engine"] == "store"}
    reach = {}
    for n in reversed(order):
        r = {n} if n in stores else set()
        for c in succ[n]:
            r |= reach[c]
        reach[n] = r
    med = statistics.median(len(r) for r in reach.values())
    shared = {i for i, r in reach.items() if len(r) > med}
    adj = collections.defaultdict(set)
    for i, dl in deps.items():
        if i in shared:
            continue
        for p, _ in dl:
            if p not in shared:
                adj[i].add(p)
                adj[p].add(i)
    comp, groups = {}, []
    for i in sorted(deps):
        if i in shared or i in comp:
            continue
        stack, g = [i], []
        comp[i] = len(groups)
        while stack:
            n = stack.pop()
            g.append(n)
            for q in adj[n]:
                if q not in comp:
                    comp[q] = len(groups)
                    stack.append(q)
        groups.append(sorted(g))
    big = [g for g in groups if len(g) > 1]

    def sig(i):
        return (ssa[i]["opcode"], ssa[i]["engine"], _alt_key(alts[i]))

    cls = {}
    ref = big[0] if big else []
    for n, i in enumerate(ref):
        cls[i] = ("g", n)
    for g in big[1:]:
        sm = difflib.SequenceMatcher(None, [sig(i) for i in ref], [sig(i) for i in g], autojunk=False)
        for tag, a0, a1, b0, b1 in sm.get_opcodes():
            if tag == "equal":
                for k in range(a1 - a0):
                    cls[g[b0 + k]] = ("g", a0 + k)
    for i in deps:
        cls.setdefault(i, ("s", i))
    ids = {k: n for n, k in enumerate(sorted(set(cls.values()), key=str))}
    return {i: ids[k] for i, k in cls.items()}, len(big)


def aggregate(ops, head, tail, color=None):
    """Classes with their encodings, window and edge rows (d, e).

    Any partition gives valid rows: d = fewest predecessors in P at latency l over the members
    of K, e = most successors in K at latency l over the members of P, window = union of the
    members' windows. With the equitable partition (default) d and e are exact."""
    if color is None:
        color = equitable_partition(ops, head, tail)
    members = collections.defaultdict(list)
    for i in color:
        members[color[i]].append(i)
    alts_of = {i: alts for i, _, alts in ops}
    deps = {i: dl for i, dl, _ in ops}
    succ_count = collections.defaultdict(collections.Counter)  # P member -> Counter[(K, lat)]
    for i, dl, _ in ops:
        for p, lat in dl:
            succ_count[p][color[i], lat] += 1
    classes = {}
    for k, ms in members.items():
        r = ms[0]
        keys = {_alt_key(alts_of[m]) for m in ms}
        assert len(keys) == 1, "a class mixes encodings"
        counts = [collections.Counter((color[p], lat) for p, lat in deps[m]) for m in ms]
        edges = []
        for pc, lat in sorted(set().union(*counts)):
            dmin = min(c[pc, lat] for c in counts)
            if dmin == 0:
                continue
            emax = max(succ_count[q][k, lat] for q in members[pc])
            edges.append((pc, lat, dmin, emax))
        classes[k] = {
            "size": len(ms),
            "alts": alts_of[r],
            "head": min(head[m] for m in ms),
            "tail": min(tail[m] for m in ms),
            "edges": edges,
            "members": ms,
        }
    return classes


def _alt_lat(alts, lat):
    """Per-encoding latency of an edge out of an op with these encodings ("_lat" overrides)."""
    return [max(lat, a.get("_lat", lat)) for a in alts]


def build(classes, horizon, integer):
    """The aggregated model at this horizon. integer=False: GLOP LP; True: CP-SAT model."""
    if integer:
        from ortools.sat.python import cp_model

        m = cp_model.CpModel()
    else:
        from ortools.linear_solver import pywraplp

        m = pywraplp.Solver.CreateSolver("GLOP")
    usage = collections.defaultdict(list)
    # cum[K, ai][t] = lanes of K issued in encoding ai by t (expression); Y[K][t] all encodings.
    issued = {}
    win = {}
    for k, c in classes.items():
        lo, hi = c["head"], horizon - 1 - c["tail"]
        if hi < lo:
            return None, f"class {k} window empty"
        win[k] = (lo, hi)
        lanes_max = 8 * c["size"]
        for ai, a in enumerate(c["alts"]):
            per_t = {}
            for t in range(lo, hi + 1):
                if a.get("alu") == 8 and len([e for e in a if not e.startswith("_")]) == 1:
                    v = m.NewIntVar(0, lanes_max, "") if integer else m.NumVar(0, lanes_max, "")
                    usage["alu", t].append((v, 1))
                    per_t[t] = (v, 1)
                else:
                    v = m.NewIntVar(0, c["size"], "") if integer else m.NumVar(0, c["size"], "")
                    for eng, units in a.items():
                        if not eng.startswith("_"):
                            usage[eng, t].append((v, units))
                    per_t[t] = (v, 8)
            issued[k, ai] = per_t
        total = sum(mult * v for ai in range(len(c["alts"])) for v, mult in issued[k, ai].values())
        if integer:
            m.Add(total == lanes_max)
        else:
            row = m.RowConstraint(lanes_max, lanes_max, "")
            for ai in range(len(c["alts"])):
                for v, mult in issued[k, ai].values():
                    row.SetCoefficient(v, mult)

    def lanes_by(k, u, ai=None):
        """[(var, mult)] of lanes of class k issued by cycle u (encoding ai, or all), and a constant."""
        lo, hi = win[k]
        ais = range(len(classes[k]["alts"])) if ai is None else [ai]
        terms = [(v, mult) for a in ais for t, (v, mult) in issued[k, a].items() if t <= u]
        return terms

    n_rows = 0
    for k, c in classes.items():
        lo, hi = win[k]
        for pc, lat, d, e in c["edges"]:
            plats = _alt_lat(classes[pc]["alts"], lat)
            plo, phi = win[pc]
            for t in range(lo, hi + 1):
                # d * Y[K,t] <= e * sum_a Y_a[P, t - lat_a]
                if all(t - pl >= phi for pl in plats):
                    continue  # P complete by then: row implied by completion
                lhs = lanes_by(k, t)
                rhs = [(v, mult) for ai, pl in enumerate(plats) for v, mult in lanes_by(pc, t - pl, ai)]
                if integer:
                    m.Add(d * sum(mult * v for v, mult in lhs) <= e * sum(mult * v for v, mult in rhs))
                else:
                    row = m.RowConstraint(-m.infinity(), 0, "")
                    coef, var_of = collections.Counter(), {}
                    for v, mult in lhs:
                        coef[v.index()] += d * mult
                        var_of[v.index()] = v
                    for v, mult in rhs:
                        coef[v.index()] -= e * mult
                        var_of[v.index()] = v
                    for idx, cf in coef.items():
                        if cf:
                            row.SetCoefficient(var_of[idx], cf)
                n_rows += 1
    for (eng, t), terms in usage.items():
        if integer:
            m.Add(sum(units * v for v, units in terms) <= CAP[eng])
        else:
            row = m.RowConstraint(-m.infinity(), CAP[eng], "")
            for v, units in terms:
                row.SetCoefficient(v, units)
    return m, {"edge_rows": n_rows}


def lp_feasible(classes, horizon):
    m, info = build(classes, horizon, integer=False)
    if m is None:
        return False, {"reason": info}
    st = m.Solve()
    from ortools.linear_solver import pywraplp

    return st == pywraplp.Solver.OPTIMAL, {"vars": m.NumVariables(), "rows": m.NumConstraints(), **info}


def decide(classes, horizon, dtime, workers, log=False):
    from ortools.sat.python import cp_model

    m, info = build(classes, horizon, integer=True)
    if m is None:
        return {"status": "INFEASIBLE", "reason": info}
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time = dtime
    s.parameters.max_time_in_seconds = 7200
    s.parameters.num_workers = workers
    s.parameters.interleave_search = workers > 1
    s.parameters.log_search_progress = log
    st = s.Solve(m)
    p = m.Proto()
    return {
        "status": s.StatusName(st),
        "horizon": horizon,
        "dtime_budget": dtime,
        "dtime_used": round(s.ResponseProto().deterministic_time, 3),
        "wall": round(s.WallTime(), 1),
        "workers": workers,
        "vars": len(p.variables),
        "constraints": len(p.constraints),
        **info,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("schedule_json")
    ap.add_argument("--fma-latency", action="store_true")
    ap.add_argument(
        "--partition",
        choices=["equitable", "groups"],
        default="equitable",
        help="equitable: exact rows, symmetry only where groups are isomorphic; groups: align the "
        "batch's groups (valid, rows weaker where groups differ)",
    )
    ap.add_argument("--lp", action="store_true", help="smallest feasible horizon of the aggregated LP (GLOP)")
    ap.add_argument("--start", type=int)
    ap.add_argument("--decide", type=int, nargs="*", help="integer feasibility at these horizons (CP-SAT)")
    ap.add_argument("--dtime", type=float, default=30.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    d = json.loads(Path(a.schedule_json).read_text())
    ops = ops_with_alternatives(d, a.fma_latency)
    head, tail, _ = heads_tails(ops)
    color = None
    if a.partition == "groups":
        color, n_groups = group_partition(d, ops)
        print(f"  groups: {n_groups}", flush=True)
    classes = aggregate(ops, head, tail, color)
    sizes = collections.Counter(c["size"] for c in classes.values())
    multi = sum(1 for c in classes.values() for _, _, dd, e in c["edges"] if dd > 1 or (e > 1 and c["size"] > 1))
    crit = max(head[i] + tail[i] + 1 for i, _, _ in ops)
    out = {
        "ops": len(ops),
        "classes": len(classes),
        "class_sizes": dict(sorted(sizes.items())),
        "edge_classes_multi": multi,
        "critical_path": crit,
        "schedule_cycles": d.get("total_cycles"),
    }
    print(json.dumps(out), flush=True)
    if a.lp:
        h = max(a.start or 0, crit)
        while True:
            ok, info = lp_feasible(classes, h)
            print(f"  LP H={h}: {'feasible' if ok else 'infeasible'} {info}", flush=True)
            if ok:
                out["lp_bound"] = h
                break
            h += 1
    for h in a.decide or []:
        r = decide(classes, h, a.dtime, a.workers, a.log)
        print(f"  IP H={h}: {r}", flush=True)
        out.setdefault("decide", []).append(r)
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
