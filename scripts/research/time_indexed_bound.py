#!/usr/bin/env python3
"""Time-indexed LP lower bound on the makespan of one emission (docs/research/cpsat-bound-diagnosis.md).

Input: a scheduler output JSON (``--output-json``; its ``ssa_ops`` give the ops, encodings and
dependencies). Output: the smallest horizon H for which the LP relaxation below is feasible.
Every schedule of the CP-SAT model of these ops (any encoding choice, any shift, lanes split
over cycles, any scratch use) gives a feasible point of the LP at its makespan, so no
schedule is shorter than the LP bound. The bound is for THIS emission, never for the problem.

The relaxation
--------------
Ops are unit tasks. Op o has encodings (alternatives) a, each a map engine -> slots:
    vector op, shiftable      {valu: 1}  or  {alu: 8}   (the 8 lanes may run in any cycles)
    vector op, not shiftable  {valu: 1}
    eliminable vbroadcast     {valu: 1}  or  {}         (dropped; edges out of it latency 0)
    SelectChoice              {flow: 1}  or  {valu: 1}  (vselect, or the FMA path's multiply_add;
                                                          its delta subtract is not charged)
    ConstChoice               one per listed encoding: load {load: 1}, add_imm {flow: 1};
                              ALU-derivable adds {alu: 1} (its extra operands are not charged)
    scalar ALU op             {alu: 1};  load / store / flow ops: 1 slot of their engine.
x[o,a,t] >= 0 is the fraction of op o issued at cycle t in encoding a, sum_{a,t} x = 1, t in
[head(o), H - 1 - tail(o)] (longest paths at minimum latency). Y[o,t] = sum_{u<=t} x[o,.,u].
Edge p -> c with latency l: Y[c,t] <= Y[p,t-l] for every t. Capacity per engine and cycle:
sum slots * x <= cap. A schedule maps to x in {0, 1/8, ..., 1}: a shifted op's lane i waits only
for its producer's lane i, so the fraction of the consumer's lanes issued by t is at most the
fraction of the producer's lanes issued by t - 1 (the edge row holds for split lanes too).
Latencies are the minimum over encodings (1; 0 out of an eliminable vbroadcast), as in
scripts/static_bounds.py. Scratch is ignored (a relaxation).

``--integer`` solves the same model as a CP-SAT integer program over lanes (x in eighths for
shiftable ops, 0/1 otherwise): the optimum of the scratch-free time-indexed relaxation, for
small instances only (solver slot S).

Run: uv run python -m scripts.research.time_indexed_bound greedy.json [--start H] [--json out]
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.static_bounds import (  # noqa: E402
    NO_SLOT_ENGINES, SHIFTABLE_OPCODES, _eliminable_vbroadcasts, static_makespan_bound,
)

CAP = {"valu": 6, "alu": 12, "load": 2, "store": 2, "flow": 1}


def ops_with_alternatives(d):
    """[(id, deps [(pred, lat)], alts [ {engine: slots} ])] for the SSA ops of a scheduler JSON."""
    ssa = {o["id"]: o for o in d.get("ssa_ops") or [] if o["engine"] != "barrier"}
    opts = d.get("run_options") or {}
    shift_on = opts.get("enable_valu_shift", True) and opts.get("valu_shift", "optimize") != "valu"
    shiftable = {i for i, o in ssa.items()
                 if shift_on and o["engine"] == "valu" and o["opcode"] in SHIFTABLE_OPCODES}
    consumers = collections.defaultdict(list)
    for o in ssa.values():
        for p in o["dep_ids"]:
            consumers[p].append(o["id"])
    elim_on = shift_on and opts.get("enable_vbroadcast_elimination", True)
    eliminable = _eliminable_vbroadcasts(ssa, consumers, shiftable) if elim_on else set()
    out = []
    for i, o in ssa.items():
        e, opc = o["engine"], o["opcode"]
        if e in NO_SLOT_ENGINES:
            alts = [{}]
        elif opc == "select_choice":
            alts = [{"flow": 1}, {"valu": 1}]
        elif opc == "const_choice":
            alts = []
            for enc in o.get("const_encodings") or [{"enc": "load"}, {"enc": "add_imm"}]:
                kind = enc.get("enc")
                alts.append({"load": 1} if kind == "load" else {"flow": 1} if kind == "add_imm" else {"alu": 1})
            if o.get("const_alu_derivable"):
                alts.append({"alu": 1})
        elif e == "valu":
            alts = [{"valu": 1}]
            if i in shiftable:
                alts.append({"alu": 8})
            if i in eliminable:
                alts.append({})
        elif e in CAP:
            alts = [{e: 1}]
        else:
            alts = [{}]
        # Deduplicate alternatives.
        seen, uniq = set(), []
        for a in alts:
            k = tuple(sorted(a.items()))
            if k not in seen:
                seen.add(k)
                uniq.append(a)
        deps = [(p, 0 if p in eliminable else 1) for p in o["dep_ids"] if p in ssa]
        for md in o.get("mem_deps") or []:
            # Memory edges: RAW/WAW latency 1, WAR latency 0; take the latency given, else 0.
            if isinstance(md, dict):
                p, lat = md.get("id", md.get("op")), md.get("latency", 0)
            elif isinstance(md, (list, tuple)):
                p, lat = md[0], (md[1] if len(md) > 1 and isinstance(md[1], int) else 0)
            else:
                p, lat = md, 0
            if p in ssa:
                deps.append((p, int(lat)))
        out.append((i, deps, uniq))
    return out


def heads_tails(ops):
    ids = [o[0] for o in ops]
    deps = {i: dl for i, dl, _ in ops}
    succ = collections.defaultdict(list)
    indeg = {i: 0 for i in ids}
    for i, dl, _ in ops:
        for p, lat in dl:
            succ[p].append((i, lat))
            indeg[i] += 1
    order, queue = [], [i for i in ids if indeg[i] == 0]
    while queue:
        n = queue.pop()
        order.append(n)
        for s, _ in succ[n]:
            indeg[s] -= 1
            if indeg[s] == 0:
                queue.append(s)
    if len(order) != len(ids):
        raise ValueError("dependency graph has a cycle")
    head = {i: 0 for i in ids}
    for n in order:
        for p, lat in deps[n]:
            head[n] = max(head[n], head[p] + lat)
    tail = {i: 0 for i in ids}
    for n in reversed(order):
        for s, lat in succ[n]:
            tail[n] = max(tail[n], tail[s] + lat)
    return head, tail, order


def make_buckets(horizon, fine=None, mid=1):
    """Partition [0, horizon) into buckets: single cycles for the first and last ``fine``
    cycles (all cycles when fine is None), the middle in chunks of ``mid`` cycles."""
    if fine is None or 2 * fine >= horizon or mid <= 1:
        return [(t, t) for t in range(horizon)]
    out = [(t, t) for t in range(fine)]
    t = fine
    while t < horizon - fine:
        e = min(t + mid, horizon - fine) - 1
        out.append((t, e))
        t = e + 1
    out += [(t, t) for t in range(horizon - fine, horizon)]
    return out


def value_words(d):
    """Scratch words of each SSA op's result: 8 for a vector dest, 1 for a scalar, 0 for none."""
    out = {}
    for o in d.get("ssa_ops") or []:
        dest = o.get("dest")
        out[o["id"]] = 0 if not dest else (8 if str(dest).endswith("_v") else 1)
    return out


def lp_feasible(ops, head, tail, horizon, time_limit=3600.0, buckets=None, scratch=None):
    """Is the bucketed time-indexed LP feasible with every op issued in [0, horizon)? (GLOP)

    ``buckets``: list of (first, last) cycles partitioning [0, horizon) (default: one per
    cycle, the exact time-indexed LP). Within a bucket the order of issue is relaxed:
    Y[o,k] = fraction of o issued by the bucket's last cycle e_k; edge p -> c (latency l):
    Y[c,k] <= Y[p, bucket(e_k - l)]; capacity per bucket cap * length. Every schedule is a
    point (a lane issued at t <= e_k is counted by k, and its partner lane at <= e_k - l by
    bucket(e_k - l)). With one-cycle buckets this is the per-cycle LP.

    ``scratch``: (budget, words, readers) adds, at every bucket end e_k, live words
    sum_v words[v] * L[v,k] <= budget with L[v,k] >= Y[def,k] - Y[r,k] for every reader r:
    a value whose definition has issued (some lane) by e_k and one of whose readers has not
    finished by e_k occupies its words at e_k (the model's [def, last read) occupancy).
    """
    from ortools.linear_solver import pywraplp

    if buckets is None:
        buckets = [(t, t) for t in range(horizon)]
    nb = len(buckets)
    bucket_at = {}
    for k, (a, b) in enumerate(buckets):
        for t in range(a, b + 1):
            bucket_at[t] = k
    lp = pywraplp.Solver.CreateSolver("GLOP")
    lp.SetNumThreads(1)
    lp.SetTimeLimit(int(time_limit * 1000))
    inf = lp.infinity()
    usage = collections.defaultdict(list)
    ycum = {}
    span = {}
    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        if hi < lo:
            return False, {"reason": f"op {i} window empty (head {lo}, tail {tail[i]})"}
        k0, k1 = bucket_at[lo], bucket_at[hi]
        span[i] = (k0, k1)
        prev = None
        for k in range(k0, k1 + 1):
            xs = []
            for a in alts:
                x = lp.NumVar(0, 1, "")
                xs.append(x)
                for eng, units in a.items():
                    usage[eng, k].append((x, units))
            y = lp.NumVar(0, 1, "")
            c = lp.RowConstraint(0, 0, "")
            c.SetCoefficient(y, 1)
            if prev is not None:
                c.SetCoefficient(prev, -1)
            for x in xs:
                c.SetCoefficient(x, -1)
            ycum[i, k] = y
            prev = y
        prev.SetLb(1)

    def yref(p, k):
        """(var or None, constant) for Y[p, k]."""
        k0, k1 = span[p]
        if k < k0:
            return None, 0.0
        if k >= k1:
            return None, 1.0
        return ycum[p, k], None

    for i, deps, alts in ops:
        k0, k1 = span[i]
        for p, lat in deps:
            for k in range(k0, k1 + 1):
                u = buckets[k][1] - lat
                kp = bucket_at.get(u, -1) if u >= 0 else -1
                var, const = yref(p, kp) if kp >= 0 else (None, 0.0)
                if const == 1.0:
                    continue
                c = lp.RowConstraint(-inf, 0 if var is not None else const, "")
                c.SetCoefficient(ycum[i, k], 1)
                if var is not None:
                    c.SetCoefficient(var, -1)
    for (eng, k), terms in usage.items():
        a, b = buckets[k]
        c = lp.RowConstraint(-inf, CAP[eng] * (b - a + 1), "")
        for x, units in terms:
            c.SetCoefficient(x, units)
    n_live = 0
    if scratch is not None:
        budget, words, readers = scratch
        live_terms = collections.defaultdict(list)
        for v, rs in readers.items():
            w = words.get(v, 0)
            if not w or v not in span or not rs:
                continue
            v0, v1 = span[v]
            rmax = max(span[r][1] for r in rs if r in span)
            for k in range(v0, min(rmax, nb - 1) + 1):
                if k >= max(span[r][1] for r in rs):
                    break
                L = lp.NumVar(0, 1, "")
                n_live += 1
                for r in rs:
                    if r not in span:
                        continue
                    yv, cv = yref(v, k)
                    yr, cr = yref(r, k)
                    # L >= Y[v,k] - Y[r,k]
                    rhs = 0.0
                    c = lp.RowConstraint(-inf, 0, "")
                    c.SetCoefficient(L, -1)
                    if yv is not None:
                        c.SetCoefficient(yv, 1)
                    else:
                        rhs -= cv
                    if yr is not None:
                        c.SetCoefficient(yr, -1)
                    else:
                        rhs += cr
                    c.SetBounds(-inf, rhs)
                live_terms[k].append((L, w))
        for k, terms in live_terms.items():
            c = lp.RowConstraint(-inf, budget, "")
            for L, w in terms:
                c.SetCoefficient(L, w)
    t0 = time.perf_counter()
    status = lp.Solve()
    info = {"variables": lp.NumVariables(), "rows": lp.NumConstraints(), "live_vars": n_live,
            "buckets": nb, "seconds": round(time.perf_counter() - t0, 2),
            "status": {pywraplp.Solver.OPTIMAL: "OPTIMAL", pywraplp.Solver.INFEASIBLE: "INFEASIBLE"}.get(status, status)}
    if status == pywraplp.Solver.OPTIMAL:
        return True, info
    if status == pywraplp.Solver.INFEASIBLE:
        return False, info
    raise RuntimeError(f"GLOP returned {status} at H={horizon} ({info})")


def ip_feasible(ops, head, tail, horizon, dtime=20.0, workers=4):
    """The relaxation as an integer program (CP-SAT): lanes in eighths, x integral.

    n[o,a,t]: lanes of op o issued at t in encoding a. The split-shift encoding ({alu: 8} of a
    shiftable op) may issue any number of its 8 lanes per cycle; every other encoding issues
    the op at once (0 or 8). Y8[o,t] = lanes issued by t. Same rows as the LP. Returns the
    CP-SAT status name (INFEASIBLE proves the relaxation, hence the model, needs > horizon).
    """
    from ortools.sat.python import cp_model

    m = cp_model.CpModel()
    usage = collections.defaultdict(list)
    Y = {}
    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        if hi < lo:
            return "INFEASIBLE"
        run = []
        for t in range(lo, hi + 1):
            for a in alts:
                if a.get("alu") == 8 and len(a) == 1:
                    n = m.NewIntVar(0, 8, "")
                    usage["alu", t].append((n, 1))
                    run.append(n)
                else:
                    b = m.NewBoolVar("")
                    run.append(8 * b)
                    for eng, units in a.items():
                        usage[eng, t].append((b, units))
            y = m.NewIntVar(0, 8, "")
            m.Add(y == sum(run))
            Y[i, t] = y
        m.Add(Y[i, hi] == 8)
    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        for p, lat in deps:
            plo, phi = head[p], horizon - 1 - tail[p]
            for t in range(lo, hi + 1):
                u = t - lat
                if u >= phi:
                    continue
                if u >= plo:
                    m.Add(Y[i, t] <= Y[p, u])
                else:
                    m.Add(Y[i, t] == 0)
    for (eng, t), terms in usage.items():
        m.Add(sum(c * v for v, c in terms) <= CAP[eng])
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time = dtime
    s.parameters.max_time_in_seconds = 3600
    s.parameters.num_workers = workers
    s.parameters.interleave_search = workers > 1
    st = s.Solve(m)
    return s.StatusName(st), round(s.WallTime(), 1), s.DeterministicTime() if hasattr(s, "DeterministicTime") else None


def schedule_point_violations(d, ops, max_report=10):
    """Check that the JSON's own schedule is a point of the relaxation's edge rows.

    Each SSA op's issue times: its ``cycle``, or its 8 lane cycles when it was shifted
    (``shifted_alu_cycles``). Row Y[c,t] <= Y[p,t-l] must hold at every t. A violation means
    the relaxation is not valid for that schedule (a latency or alternative modelled wrongly).
    """
    lanes = {int(k): v for k, v in (d.get("shifted_alu_cycles") or {}).items()}
    ssa = {o["id"]: o for o in d.get("ssa_ops") or []}

    def times(i):
        if i in lanes and len(lanes[i]) == 8:
            return sorted(lanes[i])
        c = ssa[i].get("cycle")
        return None if c is None or c < 0 else [c]

    def frac_by(ts, t):
        return sum(1 for x in ts if x <= t) / len(ts)

    bad = []
    for i, deps, _ in ops:
        ti = times(i)
        if ti is None:
            continue
        for p, lat in deps:
            tp = times(p)
            if tp is None:
                continue
            for t in sorted(set(ti)):
                if frac_by(ti, t) > frac_by(tp, t - lat) + 1e-9:
                    bad.append({"op": i, "pred": p, "lat": lat, "t": t, "op_times": ti, "pred_times": tp})
                    break
            if len(bad) >= max_report:
                return bad
    return bad


def readers_of(d):
    rd = collections.defaultdict(list)
    for o in d.get("ssa_ops") or []:
        for p in o.get("dep_ids", []):
            rd[p].append(o["id"])
    return dict(rd)


def lp_bound(d, start=None, stop=None, verbose=True, fine=None, mid=1, budget=None):
    """Smallest H (scanning up from ``start``) at which the LP is feasible."""
    ops = ops_with_alternatives(d)
    head, tail, _ = heads_tails(ops)
    crit = max(head[i] + tail[i] + 1 for i, _, _ in ops)
    static = static_makespan_bound(d)["bound"]
    scratch = (budget, value_words(d), readers_of(d)) if budget else None
    h = max(start or 0, crit, static)
    trail = []
    while stop is None or h <= stop:
        ok, info = lp_feasible(ops, head, tail, h, buckets=make_buckets(h, fine, mid), scratch=scratch)
        info["horizon"] = h
        trail.append(info)
        if verbose:
            print(f"  H={h}: {'feasible' if ok else 'infeasible'} {info}", flush=True)
        if ok:
            return {"lp_bound": h, "critical_path": crit, "static_bound": static, "ops": len(ops),
                    "fine": fine, "mid": mid, "scratch_budget": budget, "trail": trail}
        h += 1
    return {"lp_bound": None, "critical_path": crit, "static_bound": static, "ops": len(ops),
            "fine": fine, "mid": mid, "scratch_budget": budget, "trail": trail}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("schedule_json")
    ap.add_argument("--start", type=int, help="first horizon to test (default: max(critical path, static bound))")
    ap.add_argument("--stop", type=int)
    ap.add_argument("--json")
    ap.add_argument("--fine", type=int, help="single-cycle buckets only for the first/last FINE cycles")
    ap.add_argument("--mid", type=int, default=1, help="middle bucket length (with --fine)")
    ap.add_argument("--scratch-budget", type=int, help="add the scratch rows with this many words (model: 1535)")
    ap.add_argument("--no-check", action="store_true", help="skip the schedule-point check")
    ap.add_argument("--integer", action="store_true",
                    help="after the LP, solve the integer relaxation at H = LP bound, +1, ... (CP-SAT; solver slot S)")
    ap.add_argument("--dtime", type=float, default=20.0)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    d = json.loads(Path(a.schedule_json).read_text())
    bad = [] if a.no_check else schedule_point_violations(d, ops_with_alternatives(d))
    print(f"  schedule's own point violates {len(bad)} edge rows" + (f": {bad[:3]}" if bad else ""))
    res = lp_bound(d, a.start, a.stop, fine=a.fine, mid=a.mid, budget=a.scratch_budget)
    res["schedule_point_violations"] = len(bad)
    res["schedule_cycles"] = d.get("total_cycles")
    if a.integer and res["lp_bound"] is not None:
        ops = ops_with_alternatives(d)
        head, tail, _ = heads_tails(ops)
        res["integer"] = []
        h = res["lp_bound"]
        while h <= (a.stop or res["schedule_cycles"] or h + 30):
            st = ip_feasible(ops, head, tail, h, a.dtime, a.workers)
            print(f"  integer H={h}: {st}", flush=True)
            res["integer"].append({"horizon": h, "status": st[0], "wall": st[1]})
            if st[0] != "INFEASIBLE":
                break
            h += 1
    print(json.dumps({k: v for k, v in res.items() if k != "trail"}))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
