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
    SelectChoice              {flow: 1}  or  {valu: 1}  (vselect, or the FMA path's multiply_add
                                                          at its actual cycle; the SUB is omitted)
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

``--fma-latency``: a SelectChoice whose multiply-add form is a sub then a multiply_add takes 2
cycles on that path (the model's section 5d, exactly when the op has a sub_temp_vreg; the JSON
field ``select_result_latency`` carries that predicate, and a missing field counts as 1, the safe
side; ``--legacy-fma-field`` reads the older proxy, see ``select_result_latency``), so an edge out of it
waits per encoding: Y[c,t] <= sum_a Y_a[p, t - lat_a], Y_a = fraction of p issued in encoding a.
A schedule's point still satisfies it (its select is in one encoding, with that latency). This is
what makes the bound see FLOW contention between selects that become ready together.

The exported ``select_fma_slot_offset`` gives the physical VALU slot cycle relative to issue,
independently of result latency. The model may share a SUB and issue it earlier, so charging a
slot at each such select's issue can overcount. Older exports may omit uncertain slot charges.

A delta SelectChoice may also have dependencies specific to the vselect or multiply-add form.
For those edges, the consumer's cumulative issue fraction counts only the relevant form.
When the scheduler exports those edges, they apply in both latency modes.

``--integer`` solves the same model as a CP-SAT integer program over lanes (x in eighths for
shiftable ops, 0/1 otherwise): the optimum of the scratch-free time-indexed relaxation, for
small instances only (solver slot S).

Without ``--certify`` the bound is GLOP's floating-point answer, not a certificate: a float
INFEASIBLE can be numerical. Only ``--certify`` (exact integer Farkas check at bound - 1) makes the
value a proved floor.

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
    NO_SLOT_ENGINES,
    SHIFTABLE_OPCODES,
    _eliminable_vbroadcasts,
    _raw_consumers,
    static_makespan_bound,
)

CAP = {"valu": 6, "alu": 12, "load": 2, "store": 2, "flow": 1}


def select_result_latency(o, legacy_fma_field=False):
    """Cycles from issue to visible result of a SelectChoice's multiply-add encoding, as the CP-SAT
    model has it: the field ``select_result_latency`` (2 iff the op has a sub_temp_vreg; model.rs
    5d, op_times.rs ``delayed_result``). Missing: 1, the safe value (a latency the model does not
    have would make the bound stronger than the model). ``legacy_fma_field``: for JSONs written
    before the field existed, read ``select_fma_vector_ops == 2`` instead. That proxy agrees with
    the model for every production emitter, but not for a hand-built op (needs_subtraction set,
    no sub_temp_vreg); use it only on a JSON whose model was cross-checked
    (scripts/research/check_select_latency.py)."""
    if "select_result_latency" in o:
        return int(o["select_result_latency"])
    if legacy_fma_field:
        return 2 if o.get("select_fma_vector_ops") == 2 else 1
    return 1


def select_fma_slot_offset(o, legacy_fma_field=False):
    """Slot cycle relative to issue, or None when old exports do not establish a safe charge."""
    if "select_fma_slot_offset" in o:
        return int(o["select_fma_slot_offset"])
    if "select_result_latency" not in o:
        if legacy_fma_field and "select_fma_vector_ops" in o:
            return int(o["select_fma_vector_ops"] == 2)
        return None
    if o.get("select_fma_vector_ops") == 2:
        return 1  # The exporter only reports two vector ops when there is no precomputed delta.
    if o["select_result_latency"] == 1:
        return 0  # The model charges an issue-cycle slot for both delta and unshared SUB.
    # A sub_temp can coexist with a delta, or with a shared SUB that issues earlier.
    return None


def ops_with_alternatives(d, fma_latency=False, legacy_fma_field=False):
    """[(id, deps [(pred, lat)], alts [ {engine: slots} ])] for the SSA ops of a scheduler JSON.

    fma_latency: the per-select rule. A SelectChoice without a precomputed delta has latency 2 on
    its multiply-add path (sub then multiply_add; model.rs section 5d), recorded as the key "_lat"
    of that alternative (not an engine). The "_after" key holds dependencies specific to each
    encoding. Prefer the scheduler's explicit edge sets in either latency mode; for older exports
    with unconditional true-arm edges, fma_latency also enables the delta-edge relaxation."""
    ssa = {o["id"]: o for o in d.get("ssa_ops") or [] if o["engine"] != "barrier"}
    if any(op.get("vector_const_alternatives") for op in ssa.values()):
        raise ValueError("the time-indexed model does not represent vector-constant alternatives")
    opts = d.get("run_options") or {}
    if (opts.get("cpsat_tuning") or {}).get("vector_literal_splats") or any(
        op.get("literal_splat_lanes") for op in ssa.values()
    ):
        raise ValueError("the time-indexed model does not represent per-lane vector literal splats")
    shift_on = opts.get("enable_valu_shift", True) and opts.get("valu_shift", "optimize") != "valu"
    shiftable = {i for i, o in ssa.items() if shift_on and o["engine"] == "valu" and o["opcode"] in SHIFTABLE_OPCODES}
    elim_on = shift_on and opts.get("enable_vbroadcast_elimination", True)
    eliminable = _eliminable_vbroadcasts(ssa, _raw_consumers(ssa), shiftable) if elim_on else set()
    # VReg id -> SSA op that writes it (dest "v<id>_v" / "v<id>_s").
    producer_of = {}
    for i, o in ssa.items():
        dest = str(o.get("dest") or "")
        if dest.startswith("v") and "_" in dest and dest[1 : dest.index("_")].isdigit():
            producer_of[int(dest[1 : dest.index("_")])] = i

    def raw_edges(pred_ids):
        return tuple(sorted((p, 0 if p in eliminable else 1) for p in pred_ids if p in ssa))

    out = []
    for i, o in ssa.items():
        e, opc = o["engine"], o["opcode"]
        if e in NO_SLOT_ENGINES:
            alts = [{}]
        elif opc == "select_choice":
            offset = select_fma_slot_offset(o, legacy_fma_field)
            fma = {"valu": 1} if offset is not None else {}
            if offset:
                fma["_slot_offset"] = offset
            if fma_latency and select_result_latency(o, legacy_fma_field) == 2:
                fma["_lat"] = 2
            alts = [{"flow": 1}, fma]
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
        if opc == "select_choice" and ("vselect_only_deps" in o or "fma_only_deps" in o):
            vselect_only = set(o.get("vselect_only_deps") or ())
            deps = [(p, lat) for p, lat in deps if p not in vselect_only]
            for ai, pred_ids in enumerate((vselect_only, o.get("fma_only_deps") or ())):
                after = raw_edges(pred_ids)
                if after:
                    uniq[ai]["_after"] = after
        elif fma_latency and opc == "select_choice" and o.get("select_fma_vector_ops") == 1:
            # A select with a precomputed delta: its multiply-add form (one op) reads cond, base and
            # the delta, never the true arm (srcs = [cond, true, base], true = base + delta;
            # emit_select_choice_shared_delta). So the true-arm edge belongs to the vselect form
            # only, and the multiply-add form waits for the true arm's own operands (base and
            # delta) instead: per-encoding edges, key "_after". Legacy exports have an
            # unconditional true-arm edge, which implies these predecessor edges.
            srcs = o.get("srcs") or []
            true_v = srcs[1].get("VReg", {}).get("id") if len(srcs) > 1 and isinstance(srcs[1], dict) else None
            true_op = producer_of.get(true_v)
            if true_op is not None and true_op in ssa and any(p == true_op for p, _ in deps):
                deps = [(p, lat) for p, lat in deps if p != true_op]
                vselect_after = raw_edges([true_op])
                fma_after = raw_edges(ssa[true_op]["dep_ids"])
                uniq = [{**a, "_after": vselect_after} if "flow" in a else {**a, "_after": fma_after} for a in uniq]
        for md in o.get("mem_deps") or []:
            # Memory edges (schedule_output.rs MemDepOut: {source, kind, latency}); RAW/WAW latency
            # 1, WAR latency 0; take the latency given, else 0.
            if isinstance(md, dict):
                p, lat = md.get("source", md.get("id", md.get("op"))), md.get("latency", 0)
            elif isinstance(md, (list, tuple)):
                p, lat = md[0], (md[1] if len(md) > 1 and isinstance(md[1], int) else 0)
            else:
                p, lat = md, 0
            if p in ssa:
                deps.append((p, int(lat)))
        out.append((i, deps, uniq))
    return out


def graph_sha256(ops):
    """Digest of exactly what the bound depends on: op ids, dependencies with latencies, and
    each op's alternatives. A certificate applies to a build whose ssa_ops give the same digest."""
    import hashlib

    canon = sorted((i, sorted(deps), sorted(sorted(a.items()) for a in alts)) for i, deps, alts in ops)
    return hashlib.sha256(json.dumps(canon, separators=(",", ":")).encode()).hexdigest()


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


def lp_feasible(ops, head, tail, horizon, time_limit=3600.0, buckets=None, scratch=None, certify=False):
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
    yalt = {}
    alts_of = {i: alts for i, _, alts in ops}
    span = {}
    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        if hi < lo:
            return False, {"reason": f"op {i} window empty (head {lo}, tail {tail[i]})"}
        k0, k1 = bucket_at[lo], bucket_at[hi]
        span[i] = (k0, k1)
        prev = None
        alt_lat = any("_lat" in a or "_after" in a for a in alts)
        prev_alt = [None] * len(alts)
        for k in range(k0, k1 + 1):
            xs = []
            for ai, a in enumerate(alts):
                first, last = buckets[k]
                offset = a.get("_slot_offset", 0)
                first_slot_bucket = bucket_at.get(first + offset)
                last_slot_bucket = bucket_at.get(last + offset)
                x = lp.NumVar(0, int(first_slot_bucket is not None), "")
                xs.append(x)
                # A shifted slot crossing a bucket boundary could belong to either capacity
                # row. Omit that charge in the bucketed relaxation.
                if first_slot_bucket is not None and first_slot_bucket == last_slot_bucket:
                    for eng, units in a.items():
                        if not eng.startswith("_"):
                            usage[eng, first_slot_bucket].append((x, units))
                if alt_lat:
                    # Y_a[o,k]: fraction of o issued in encoding a by bucket k.
                    ya = lp.NumVar(0, 1, "")
                    c = lp.RowConstraint(0, 0, "")
                    c.SetCoefficient(ya, 1)
                    c.SetCoefficient(x, -1)
                    if prev_alt[ai] is not None:
                        c.SetCoefficient(prev_alt[ai], -1)
                    yalt[i, ai, k] = ya
                    prev_alt[ai] = ya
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

    def yalt_ref(p, ai, k):
        """Variable for the fraction of p issued in encoding ai by bucket k (None before p's
        window; after it, the last bucket's variable)."""
        k0, k1 = span[p]
        if k < k0:
            return None
        return yalt[p, ai, min(k, k1)]

    def add_edge_rows(lhs_of_k, k0, k1, p, lat):
        """lhs(k) <= fraction of p visible by the end of bucket k (issued at least lat, or its
        encoding's own latency, earlier), for buckets k0..k1."""
        palts = alts_of[p]
        for k in range(k0, k1 + 1):
            c = lp.RowConstraint(-inf, 0, "")
            c.SetCoefficient(lhs_of_k(k), 1)
            if any("_lat" in a or "_after" in a for a in palts):
                for ai, a in enumerate(palts):
                    u = buckets[k][1] - max(lat, a.get("_lat", lat))
                    kp = bucket_at.get(u, -1) if u >= 0 else -1
                    var = yalt_ref(p, ai, kp) if kp >= 0 else None
                    if var is not None:
                        c.SetCoefficient(var, c.GetCoefficient(var) - 1)
            else:
                u = buckets[k][1] - lat
                kp = bucket_at.get(u, -1) if u >= 0 else -1
                var, const = yref(p, kp) if kp >= 0 else (None, 0.0)
                if var is not None:
                    c.SetCoefficient(var, -1)
                else:
                    c.SetBounds(-inf, const)

    for i, deps, alts in ops:
        k0, k1 = span[i]
        for ai, a in enumerate(alts):
            for p, lat in a.get("_after", ()):
                add_edge_rows(lambda k, i=i, ai=ai: yalt[i, ai, k], k0, k1, p, lat)
        for p, lat in deps:
            palts = alts_of[p]
            if any("_lat" in a or "_after" in a for a in palts):
                # Encoding-dependent latency: Y[c,k] <= sum_a Y_a[p, bucket(e_k - lat_a)].
                for k in range(k0, k1 + 1):
                    c = lp.RowConstraint(-inf, 0, "")
                    c.SetCoefficient(ycum[i, k], 1)
                    for ai, a in enumerate(palts):
                        u = buckets[k][1] - max(lat, a.get("_lat", lat))
                        kp = bucket_at.get(u, -1) if u >= 0 else -1
                        var = yalt_ref(p, ai, kp) if kp >= 0 else None
                        if var is not None:
                            c.SetCoefficient(var, c.GetCoefficient(var) - 1)
                continue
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
    info = {
        "variables": lp.NumVariables(),
        "rows": lp.NumConstraints(),
        "live_vars": n_live,
        "buckets": nb,
        "seconds": round(time.perf_counter() - t0, 2),
        "status": {pywraplp.Solver.OPTIMAL: "OPTIMAL", pywraplp.Solver.INFEASIBLE: "INFEASIBLE"}.get(status, status),
    }
    if status == pywraplp.Solver.OPTIMAL:
        return True, info
    if status == pywraplp.Solver.INFEASIBLE:
        if certify:
            info["certificate"] = farkas_certificate(lp)
        return False, info
    raise RuntimeError(f"GLOP returned {status} at H={horizon} ({info})")


def farkas_certificate(lp, scale=10**6):
    """Exact infeasibility certificate for the GLOP model ``lp`` (rows lo <= a.x <= hi, bounds
    l <= x <= u, all data integral).

    Solves the elastic copy (every row may be violated by a nonnegative slack, minimise the
    total slack), takes its row duals y, rounds them to integers at ``scale`` and checks in
    exact integer arithmetic that for g = sum_r y_r a_r
        sum_j min(g_j l_j, g_j u_j)  >  sum_r (y_r hi_r if y_r > 0 else y_r lo_r).
    The left side is a lower bound of g.x and the right side an upper bound of y.(A x) over the
    box and the rows, so no x satisfies both: the LP is infeasible. Returns a dict with
    ``valid`` and the margin (in units of 1/scale); the check never trusts a float.
    """
    from ortools.linear_solver import linear_solver_pb2, pywraplp

    proto = linear_solver_pb2.MPModelProto()
    lp.ExportModelToProto(proto)
    nvar = len(proto.variable)
    rows = []
    for c in proto.constraint:
        coeffs = {int(v): int(round(a)) for v, a in zip(c.var_index, c.coefficient)}
        lo = None if c.lower_bound == -float("inf") or c.lower_bound < -1e300 else int(round(c.lower_bound))
        hi = None if c.upper_bound == float("inf") or c.upper_bound > 1e300 else int(round(c.upper_bound))
        rows.append((coeffs, lo, hi))
    bounds = [(int(round(v.lower_bound)), int(round(v.upper_bound))) for v in proto.variable]
    # Elastic LP.
    el = pywraplp.Solver.CreateSolver("GLOP")
    el.SetNumThreads(1)
    xs = [el.NumVar(l, u, "") for l, u in bounds]
    cons = []
    obj = el.Objective()
    for coeffs, lo, hi in rows:
        c = el.RowConstraint(-el.infinity() if lo is None else lo, el.infinity() if hi is None else hi, "")
        for j, a in coeffs.items():
            c.SetCoefficient(xs[j], a)
        if hi is not None:
            sp = el.NumVar(0, el.infinity(), "")
            c.SetCoefficient(sp, -1)
            obj.SetCoefficient(sp, 1)
        if lo is not None:
            sm = el.NumVar(0, el.infinity(), "")
            c.SetCoefficient(sm, 1)
            obj.SetCoefficient(sm, 1)
        cons.append(c)
    obj.SetMinimization()
    if el.Solve() != pywraplp.Solver.OPTIMAL:
        return {"valid": False, "reason": "elastic LP not optimal"}
    duals = [c.dual_value() for c in cons]

    def check(sign):
        y = [int(round(sign * d * scale)) for d in duals]
        g = [0] * nvar
        rhs = 0
        for yr, (coeffs, lo, hi) in zip(y, rows):
            if yr == 0:
                continue
            if yr > 0:
                if hi is None:
                    return None
                rhs += yr * hi
            else:
                if lo is None:
                    return None
                rhs += yr * lo
            for j, a in coeffs.items():
                g[j] += yr * a
        lhs = sum(min(gj * l, gj * u) for gj, (l, u) in zip(g, bounds))
        return lhs - rhs

    for sign in (1, -1):
        margin = check(sign)
        if margin is not None and margin > 0:
            return {
                "valid": True,
                "margin": margin,
                "scale": scale,
                "elastic_objective": round(obj.Value(), 6),
                "rows": len(rows),
                "variables": nvar,
            }
    return {"valid": False, "elastic_objective": round(obj.Value(), 6)}


def ip_solve(ops, head, tail, horizon, dtime=20.0, workers=4, minimize=False, lb=0, log=False, *, wall=7200.0):
    """The relaxation as an integer program (CP-SAT): lanes in eighths, x integral.

    n[o,a,t]: lanes of op o issued at t in encoding a. The split-shift encoding ({alu: 8} of a
    shiftable op) may issue any number of its 8 lanes per cycle; every other encoding issues
    the op at once (0 or 8). Y8[o,t] = lanes issued by t. Same rows as the LP.
    minimize=False: feasibility within ``horizon`` (INFEASIBLE proves the relaxation, hence the
    model, needs more). minimize=True: minimise the makespan M (M >= t + 1 for every lane of a
    sink issued at t) within ``horizon``; returns status, objective and best bound.
    """
    from ortools.sat.python import cp_model

    from scripts.research.solver_budget import budget_stop

    m = cp_model.CpModel()
    usage = collections.defaultdict(list)
    issue = collections.defaultdict(list)  # op -> [(t, alt index, lanes expr)]
    succ = collections.Counter(p for _, deps, _ in ops for p, _ in deps)
    M = m.NewIntVar(lb, horizon, "makespan") if minimize else None
    Y = {}
    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        if hi < lo:
            return {
                "status": "INFEASIBLE",
                "dtime_budget": dtime,
                "dtime_used": 0.0,
                "stopped_on": "proof",
                "complete": True,
            }
        run = []
        sink = minimize and succ[i] == 0
        for t in range(lo, hi + 1):
            for ai, a in enumerate(alts):
                slot_cycle = t + a.get("_slot_offset", 0)
                if slot_cycle >= horizon:
                    continue
                if a.get("alu") == 8 and len(a) == 1:
                    n = m.NewIntVar(0, 8, "")
                    usage["alu", t].append((n, 1))
                    run.append(n)
                    issue[i].append((t, ai, n, 1))
                    if sink:
                        any_lane = m.NewBoolVar("")
                        m.Add(n <= 8 * any_lane)
                        m.Add(M >= t + 1).OnlyEnforceIf(any_lane)
                else:
                    b = m.NewBoolVar("")
                    run.append(8 * b)
                    issue[i].append((t, ai, b, 8))
                    for eng, units in a.items():
                        if not eng.startswith("_"):
                            usage[eng, slot_cycle].append((b, units))
                    if sink or (minimize and slot_cycle != t):
                        m.Add(M >= slot_cycle + 1).OnlyEnforceIf(b)
            y = m.NewIntVar(0, 8, "")
            m.Add(y == sum(run))
            Y[i, t] = y
        m.Add(Y[i, hi] == 8)
    alts_of = {i: alts for i, _, alts in ops}
    lanes_by = collections.defaultdict(list)  # (op, alt) -> [(t, lanes var, multiplier)]
    for i, lst in issue.items():
        for t, ai, v, k in lst:
            lanes_by[i, ai].append((t, v, k))

    def alt_lanes_by(p, ai, u):
        """Lanes of p issued in encoding ai at cycles <= u (a linear expression)."""
        return sum(k * v for t, v, k in lanes_by[p, ai] if t <= u)

    def visible_lanes(p, lat, t):
        """Lanes of p visible at t (issued at least lat, or its encoding's latency, earlier)."""
        palts = alts_of[p]
        return sum(alt_lanes_by(p, ai, t - max(lat, a.get("_lat", lat))) for ai, a in enumerate(palts))

    for i, deps, alts in ops:
        lo, hi = head[i], horizon - 1 - tail[i]
        for ai, a in enumerate(alts):
            for p, lat in a.get("_after", ()):
                for t in range(lo, hi + 1):
                    m.Add(alt_lanes_by(i, ai, t) <= visible_lanes(p, lat, t))
        for p, lat in deps:
            plo, phi = head[p], horizon - 1 - tail[p]
            palts = alts_of[p]
            if any("_lat" in a or "_after" in a for a in palts):
                for t in range(lo, hi + 1):
                    m.Add(
                        Y[i, t]
                        <= sum(alt_lanes_by(p, ai, t - max(lat, a.get("_lat", lat))) for ai, a in enumerate(palts))
                    )
                continue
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
    if minimize:
        m.Minimize(M)
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time = dtime
    s.parameters.max_time_in_seconds = wall
    s.parameters.num_workers = workers
    s.parameters.interleave_search = workers > 1
    s.parameters.log_search_progress = log
    st = s.Solve(m)
    response = s.ResponseProto()
    status = s.StatusName(st)
    stopped_on = budget_stop(status, response.deterministic_time, dtime, response.wall_time, wall)
    out = {
        "status": status,
        "dtime_budget": dtime,
        "dtime_used": response.deterministic_time,
        "stopped_on": stopped_on,
        "complete": stopped_on in ("proof", "dtime"),
        "variables": len(m.Proto().variables),
        "constraints": len(m.Proto().constraints),
    }
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        # The relaxation's schedule: op -> [[cycle, encoding index, lanes], ...] (alternatives
        # as listed by ops_with_alternatives; lanes 8 = the whole op).
        out["schedule"] = {
            i: [[t, ai, s.Value(v) * k] for t, ai, v, k in lst if s.Value(v)] for i, lst in issue.items()
        }
    if minimize and st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        out.update(objective=s.ObjectiveValue(), bound=s.BestObjectiveBound())
    elif minimize:
        out.update(bound=s.BestObjectiveBound())
    return out


def schedule_point_violations(d, ops, max_report=None):
    """Check precedence and the makespan window for the schedule's recorded issue times.

    The lowered vselect or multiply_add identifies the form of a SelectChoice. If the form
    is absent, check unconditional edges at the minimum latency over potential forms and
    skip form-specific edges. This diagnostic does not check capacity or scratch rows.
    """
    lanes = {int(k): v for k, v in (d.get("shifted_alu_cycles") or {}).items()}
    ssa = {o["id"]: o for o in d.get("ssa_ops") or []}
    forms = {"vselect": 0, "multiply_add": 1}
    chosen = {
        o["from_select_choice"]: forms[o["opcode"]]
        for o in d.get("ops") or []
        if o.get("from_select_choice") is not None and o.get("opcode") in forms
    }

    def times(i):
        if i in lanes and len(lanes[i]) == 8:
            return sorted(lanes[i])
        c = ssa[i].get("cycle")
        return None if c is None or c < 0 else [c]

    def frac_by(ts, t):
        return sum(1 for x in ts if x <= t) / len(ts)

    possible = {
        i: [alts[chosen[i]]] if i in chosen and ssa[i]["opcode"] == "select_choice" else alts for i, _, alts in ops
    }
    horizon = d.get("total_cycles")
    bad = []
    for i, deps, _ in ops:
        ti = times(i)
        if ti is None:
            continue
        if len(possible[i]) == 1:
            deps = [*deps, *possible[i][0].get("_after", ())]
        if horizon is not None:
            slot = max(ti) + min(a.get("_slot_offset", 0) for a in possible[i])
            if slot >= horizon:
                bad.append({"kind": "horizon", "op": i, "slot_cycle": slot, "horizon": horizon})
        for p, lat in deps:
            tp = times(p)
            if tp is None:
                continue
            lat = min(max(lat, a.get("_lat", lat)) for a in possible[p])
            for t in sorted(set(ti)):
                if frac_by(ti, t) > frac_by(tp, t - lat) + 1e-9:
                    bad.append(
                        {"kind": "precedence", "op": i, "pred": p, "lat": lat, "t": t, "op_times": ti, "pred_times": tp}
                    )
                    break
    return bad[:max_report]


def readers_of(d):
    rd = collections.defaultdict(list)
    for o in d.get("ssa_ops") or []:
        vselect_only = set(o.get("vselect_only_deps") or ())
        for p in o.get("dep_ids", []):
            if p not in vselect_only:
                rd[p].append(o["id"])
    return dict(rd)


def lp_bound(
    d,
    start=None,
    stop=None,
    verbose=True,
    fine=None,
    mid=1,
    budget=None,
    certify=False,
    fma_latency=False,
    legacy_fma_field=False,
):
    """Smallest H (scanning up from ``start``) at which the LP is feasible."""
    ops = ops_with_alternatives(d, fma_latency, legacy_fma_field)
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
            out = {
                "lp_bound": h,
                "critical_path": crit,
                "static_bound": static,
                "ops": len(ops),
                "fine": fine,
                "mid": mid,
                "scratch_budget": budget,
                "trail": trail,
            }
            if certify and h - 1 >= crit:
                ok1, info1 = lp_feasible(
                    ops, head, tail, h - 1, buckets=make_buckets(h - 1, fine, mid), scratch=scratch, certify=True
                )
                out["certificate_at"] = h - 1
                out["certificate"] = info1.get("certificate") if not ok1 else {"valid": False, "reason": "feasible"}
                if verbose:
                    print(f"  certificate that H={h - 1} is infeasible: {out['certificate']}", flush=True)
            return out
        h += 1
    return {
        "lp_bound": None,
        "critical_path": crit,
        "static_bound": static,
        "ops": len(ops),
        "fine": fine,
        "mid": mid,
        "scratch_budget": budget,
        "trail": trail,
    }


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
    ap.add_argument(
        "--fma-latency",
        action="store_true",
        help="a select without a precomputed delta has latency 2 on the multiply-add path (as in the model)",
    )
    ap.add_argument(
        "--legacy-fma-field",
        action="store_true",
        help="for older JSON without timing metadata, infer the multiply-add slot offset and, with "
        "--fma-latency, result latency from select_fma_vector_ops "
        "(cross-check the model first: scripts/research/check_select_latency.py)",
    )
    ap.add_argument(
        "--certify",
        action="store_true",
        help="check exactly (integer Farkas multipliers) that H = bound - 1 is infeasible",
    )
    ap.add_argument(
        "--integer",
        action="store_true",
        help="after the LP, minimise the makespan of the integer relaxation (CP-SAT; a solver slot)",
    )
    ap.add_argument("--dtime", type=float, default=20.0)
    ap.add_argument(
        "--feasibility",
        action="store_true",
        help="with --integer: feasibility within --horizon instead of minimising (INFEASIBLE = bound > horizon)",
    )
    ap.add_argument("--horizon", type=int, help="horizon of the integer relaxation (default: the schedule's cycles)")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    d = json.loads(Path(a.schedule_json).read_text())
    ops = ops_with_alternatives(d, a.fma_latency, a.legacy_fma_field)
    bad = None if a.no_check else schedule_point_violations(d, ops)
    if bad is None:
        print("  schedule-point check skipped")
    else:
        print(
            f"  schedule-point check found {len(bad)} precedence or horizon violations"
            + (f": {bad[:3]}" if bad else "")
        )
    res = lp_bound(
        d,
        a.start,
        a.stop,
        fine=a.fine,
        mid=a.mid,
        budget=a.scratch_budget,
        certify=a.certify,
        fma_latency=a.fma_latency,
        legacy_fma_field=a.legacy_fma_field,
    )
    res["fma_latency"] = a.fma_latency
    res["legacy_fma_field"] = a.legacy_fma_field
    res["ssa_sha256"] = graph_sha256(ops)
    res["schedule_point_violations"] = None if bad is None else len(bad)
    res["schedule_cycles"] = d.get("total_cycles")
    if a.integer and (res["lp_bound"] is not None or (a.feasibility and a.horizon)):
        head, tail, _ = heads_tails(ops)
        horizon = a.horizon or res["schedule_cycles"] or res["lp_bound"] + 30
        r = ip_solve(ops, head, tail, horizon, a.dtime, a.workers, minimize=not a.feasibility, lb=res["lp_bound"] or 0)
        print(f"  integer relaxation within {horizon}: { {k: v for k, v in r.items() if k != 'schedule'} }", flush=True)
        res["integer"] = dict(r, horizon=horizon, dtime=a.dtime, workers=a.workers)
    print(json.dumps({k: v for k, v in res.items() if k != "trail"}))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
