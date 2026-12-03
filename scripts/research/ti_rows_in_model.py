#!/usr/bin/env python3
"""Time-indexed rows INSIDE an exported CP-SAT model (redundant; D-argued like the external LP).

Question (levels table): CP-SAT has its own LP. If the time-indexed formulation is in the model
as redundant rows, does CP-SAT's bound reach the certified time-indexed bound without being told,
and does the search use it at nodes?

Given an exported model (``*.pb``) and the scheduler JSON of the same op list (``ssa_ops``, the
op order of the model's ``c<idx>`` variables), this adds:

- issue literals x[i,t] for every cycle t in the domain of ``c<i>``, channelled to it
  (sum_t x = 1, sum_t t*x = c, x[i,t] => c == t), and prefix sums Y[i,t] = Y[i,t-1] + x[i,t];
- per-engine, per-cycle capacity rows over those literals (an op counted only where the model
  certainly puts a slot at its own cycle, so every row undercounts and excludes no schedule):
    VALU  6: vector ops at c when not shifted (v >= x - shift); not selects (their multiply_add
             sits at fma_cycle), not eliminable vbroadcasts, not CSE subs;
    ALU  12: lanes of shifted ops (b[i,k,t] <=> alu_c<i>_<k> == t, n[i,t] >= sum_k b - 8(1-shift))
             plus scalar ALU ops; not ALU-derived constants;
    LOAD  2: load ops, binary ConstChoice not on add_imm (l >= x - y); N-way ConstChoice skipped;
    STORE 2: store ops;
    FLOW  1: flow ops, selects not on the multiply-add path (f >= x - fma), binary ConstChoice on
             add_imm (f >= x + y - 1);
- disaggregated precedence rows on c: Y[c,t] <= Y[p,t-l] with l = 0 out of an eliminable
  vbroadcast, else 1 (c is the first lane of a shifted op, and the model's lane-wise precedence
  implies c_cons >= c_prod + 1); for a select without a precomputed delta, the multiply-add form
  adds a cycle: Y[c,t] <= Y[p,t-2] + g[p,t-1] with g <= x[p,t-1], g <= 1 - fma (#335's rule);
  for a select with a precomputed delta the true-arm edge is left out (the multiply-add form does
  not read it after W3's fix).

Validity: every row is implied for every schedule of the model (argued per row above, the same
argument as scripts/research/time_indexed_bound.py), so the rows are D-argued, not proved.
``check`` evaluates the added rows on a known solution of the model (e.g. a proved optimum): a
violated row would mean the argument is wrong for that row.

Run (no solver):  uv run python -m scripts.research.ti_rows_in_model add MODEL.pb SCHED.json OUT.pb
                  uv run python -m scripts.research.ti_rows_in_model check MODEL.pb SCHED.json SOL.json
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.static_bounds import SHIFTABLE_OPCODES, _eliminable_vbroadcasts  # noqa: E402

CAP = {"valu": 6, "alu": 12, "load": 2, "store": 2, "flow": 1}


def load(path):
    from ortools.sat import cp_model_pb2

    m = cp_model_pb2.CpModelProto()
    m.ParseFromString(Path(path).read_bytes())
    return m


def domain_values(var):
    d = list(var.domain)
    out = []
    for a, b in zip(d[0::2], d[1::2]):
        out.extend(range(a, b + 1))
    return out


class Builder:
    """Collects new variables and constraints as plain records, so the same rows can be added to
    a proto or evaluated on a solution."""

    def __init__(self, n_vars):
        self.n = n_vars
        self.vars = []  # (lo, hi, name)
        self.rows = []  # (terms [(var, coeff)], lo, hi, enforcement [lit], tag)

    def var(self, lo, hi, name):
        self.vars.append((lo, hi, name))
        self.n += 1
        return self.n - 1

    def row(self, terms, lo, hi, tag, enforce=()):
        self.rows.append((terms, lo, hi, list(enforce), tag))


def build(m, d, fma_latency=True, horizon=None):
    names = {v.name: i for i, v in enumerate(m.variables)}
    ops = [o for o in d["ssa_ops"] if o["engine"] != "barrier"]
    idx_of = {o["id"]: i for i, o in enumerate(ops)}
    ssa = {o["id"]: o for o in ops}
    consumers = collections.defaultdict(list)
    for o in ops:
        for p in o["dep_ids"]:
            consumers[p].append(o["id"])
    opts = d.get("run_options") or {}
    shift_on = opts.get("enable_valu_shift", True) and opts.get("valu_shift", "optimize") != "valu"
    shiftable = {o["id"] for o in ops if shift_on and o["engine"] == "valu" and o["opcode"] in SHIFTABLE_OPCODES}
    elim_on = shift_on and opts.get("enable_vbroadcast_elimination", True)
    eliminable = _eliminable_vbroadcasts(ssa, consumers, shiftable) if elim_on else set()
    producer_of = {}
    for o in ops:
        dest = str(o.get("dest") or "")
        mm = re.match(r"v(\d+)_", dest)
        if mm:
            producer_of[int(mm.group(1))] = o["id"]

    # Static tails (longest path to the end at minimum latency): with a horizon H (a known
    # schedule's makespan), op i issues at most at H - 1 - tail(i), so its literals stop there.
    from scripts.research.time_indexed_bound import heads_tails, ops_with_alternatives

    _, tail_of, _ = heads_tails(ops_with_alternatives(d))
    B = Builder(len(m.variables))
    X, Y, win = {}, {}, {}
    for i, o in enumerate(ops):
        cn = f"c{i}"
        if cn not in names:
            continue
        cv = names[cn]
        ts = domain_values(m.variables[cv])
        if horizon is not None:
            ts = [t for t in ts if t <= horizon - 1 - tail_of[o["id"]]]
        win[i] = ts
        xs = []
        for t in ts:
            x = B.var(0, 1, f"ti_x_{i}_{t}")
            X[i, t] = x
            xs.append((x, t))
            B.row([(cv, 1)], t, t, "channel_eq", enforce=[x])
        B.row([(x, 1) for x, _ in xs], 1, 1, "channel_one")
        B.row([(x, t) for x, t in xs] + [(cv, -1)], 0, 0, "channel_sum")
        prev = None
        for t in ts:
            y = B.var(0, 1, f"ti_y_{i}_{t}")
            Y[i, t] = y
            B.row([(y, 1), (X[i, t], -1)] + ([(prev, -1)] if prev is not None else []), 0, 0, "prefix")
            prev = y

    def yref(i, t):
        """(var or None, const) for Y[i, t]."""
        ts = win[i]
        if t < ts[0]:
            return None, 0
        if t >= ts[-1]:
            return None, 1
        # domains can have holes: the largest t' <= t in the window
        while (i, t) not in Y:
            t -= 1
        return Y[i, t], None

    usage = collections.defaultdict(list)  # (engine, t) -> [(var, coeff)]

    def lit(n):
        return names.get(n)

    for i, o in enumerate(ops):
        if i not in win:
            continue
        e, opc, sid = o["engine"], o["opcode"], o["id"]
        for t in win[i]:
            x = X[i, t]
            if opc == "select_choice":
                fma = lit(f"select_choice_{i}")
                if fma is None:
                    usage["flow", t].append((x, 1))
                else:
                    f = B.var(0, 1, f"ti_f_{i}_{t}")
                    B.row([(f, 1), (x, -1), (fma, 1)], 0, 1, "and_flow_select")
                    usage["flow", t].append((f, 1))
            elif opc == "const_choice":
                y = lit(f"const_choice_{i}")
                if y is None:
                    continue  # N-way: skipped (undercount)
                ld = B.var(0, 1, f"ti_l_{i}_{t}")
                B.row([(ld, 1), (x, -1), (y, 1)], 0, 1, "and_load_const")
                usage["load", t].append((ld, 1))
                fl = B.var(0, 1, f"ti_fc_{i}_{t}")
                B.row([(fl, 1), (x, -1), (y, -1)], -1, 1, "and_flow_const")
                usage["flow", t].append((fl, 1))
            elif e == "valu":
                if sid in eliminable:
                    continue
                sh = lit(f"shift_{i}") if sid in shiftable else None
                if sh is None:
                    usage["valu", t].append((x, 1))
                else:
                    v = B.var(0, 1, f"ti_v_{i}_{t}")
                    B.row([(v, 1), (x, -1), (sh, 1)], 0, 1, "and_valu")
                    usage["valu", t].append((v, 1))
            elif e in CAP:
                usage[e, t].append((x, 1))
        sh = lit(f"shift_{i}") if sid in shiftable else None
        if sh is not None and all(lit(f"alu_c{i}_{k}") is not None for k in range(8)):
            lanes = [lit(f"alu_c{i}_{k}") for k in range(8)]
            lane_dom = [set(domain_values(m.variables[ln])) for ln in lanes]
            if horizon is not None:
                lane_dom = [{t for t in dm if t <= horizon - 1 - tail_of[sid]} for dm in lane_dom]
            lane_ts = sorted(set().union(*lane_dom))
            for t in lane_ts:
                bs = []
                for k, ln in enumerate(lanes):
                    if t not in lane_dom[k]:
                        continue
                    b = B.var(0, 1, f"ti_b_{i}_{k}_{t}")
                    B.row([(ln, 1)], t, t, "lane_eq", enforce=[b])
                    bs.append(b)
                if not bs:
                    continue
                n = B.var(0, 8, f"ti_n_{i}_{t}")
                # n >= sum b - 8 (1 - shift)
                B.row([(n, 1)] + [(b, -1) for b in bs] + [(sh, -8)], -8, 8, "alu_lanes")
                usage["alu", t].append((n, 1))
    # lane channel: each lane takes exactly one cycle (sum_t b[i,k,t] = 1)
    lane_lits = collections.defaultdict(list)
    for vi, (_, _, nm) in enumerate(B.vars):
        mm = re.match(r"ti_b_(\d+)_(\d+)_(\d+)$", nm)
        if mm:
            lane_lits[int(mm.group(1)), int(mm.group(2))].append(vi + len(m.variables))
    for (_i, _k), bs in lane_lits.items():
        B.row([(b, 1) for b in bs], 1, 1, "lane_one")
    for (eng, t), terms in usage.items():
        B.row(terms, 0, CAP[eng], f"cap_{eng}")

    for i, o in enumerate(ops):
        if i not in win:
            continue
        deps = [(p, 0 if p in eliminable else 1) for p in o["dep_ids"] if p in ssa]
        if o["opcode"] == "select_choice" and o.get("select_fma_vector_ops", 2) == 1:
            srcs = o.get("srcs") or []
            tv = srcs[1].get("VReg", {}).get("id") if len(srcs) > 1 and isinstance(srcs[1], dict) else None
            deps = [(p, lat) for p, lat in deps if p != producer_of.get(tv)]
        for p, lat in deps:
            pi = idx_of[p]
            if pi not in win:
                continue
            two_op = (
                fma_latency
                and ssa[p]["opcode"] == "select_choice"
                and ssa[p].get("select_fma_vector_ops", 2) == 2
                and lit(f"select_choice_{pi}") is not None
            )
            for t in win[i]:
                yc = Y[i, t]
                if two_op:
                    var, const = yref(pi, t - 2)
                    terms = [(yc, 1)] + ([(var, -1)] if var is not None else [])
                    rhs = const or 0
                    if (pi, t - 1) in X:
                        g = B.var(0, 1, f"ti_g_{pi}_{t - 1}_{i}")
                        B.row([(g, 1), (X[pi, t - 1], -1)], -1, 0, "g_le_x")
                        B.row([(g, 1), (lit(f"select_choice_{pi}"), 1)], 0, 1, "g_le_notfma")
                        terms.append((g, -1))
                    B.row(terms, -(1 << 20), rhs, "prec_fma")
                else:
                    var, const = yref(pi, t - lat)
                    if const == 1:
                        continue
                    B.row([(yc, 1)] + ([(var, -1)] if var is not None else []), -(1 << 20), const or 0, "prec")
    return B


def add_to_proto(m, B):
    from ortools.sat import cp_model_pb2

    out = cp_model_pb2.CpModelProto()
    out.CopyFrom(m)
    for lo, hi, name in B.vars:
        v = out.variables.add()
        v.name = name
        v.domain.extend([lo, hi])
    for terms, lo, hi, enf, tag in B.rows:
        c = out.constraints.add()
        c.name = f"ti_{tag}"
        c.enforcement_literal.extend(enf)
        agg = collections.Counter()
        for v, k in terms:
            agg[v] += k
        for v, k in sorted(agg.items()):
            if k:
                c.linear.vars.append(v)
                c.linear.coeffs.append(k)
        c.linear.domain.extend([lo, hi])
    return out


def check(m, B, sol):
    """Values for the new variables from a solution of the original model, then evaluate every
    added row. Returns violated rows (tag, detail)."""
    vals = list(sol)
    names = {v.name: i for i, v in enumerate(m.variables)}
    newv = {}
    pending = []
    for k, (lo, hi, name) in enumerate(B.vars):
        newv[name] = len(m.variables) + k
    full = vals + [None] * len(B.vars)

    def val(name):
        return full[names[name]] if name in names else full[newv[name]]

    for name, vi in newv.items():
        mm = re.match(r"ti_x_(\d+)_(-?\d+)$", name)
        if mm:
            full[vi] = int(val(f"c{mm.group(1)}") == int(mm.group(2)))
            continue
        mm = re.match(r"ti_b_(\d+)_(\d+)_(-?\d+)$", name)
        if mm:
            full[vi] = int(val(f"alu_c{mm.group(1)}_{mm.group(2)}") == int(mm.group(3)))
            continue
        pending.append((name, vi))
    for name, vi in pending:
        kind, *rest = name[3:].split("_")
        i = int(rest[0])
        if kind == "y":
            t = int(rest[1])
            full[vi] = int(val(f"c{i}") <= t)
        elif kind == "f":
            full[vi] = int(val(f"c{i}") == int(rest[1]) and val(f"select_choice_{i}") == 0)
        elif kind == "l":
            full[vi] = int(val(f"c{i}") == int(rest[1]) and val(f"const_choice_{i}") == 0)
        elif kind == "fc":
            full[vi] = int(val(f"c{i}") == int(rest[1]) and val(f"const_choice_{i}") == 1)
        elif kind == "v":
            full[vi] = int(val(f"c{i}") == int(rest[1]) and val(f"shift_{i}") == 0)
        elif kind == "n":
            t = int(rest[1])
            full[vi] = sum(val(f"alu_c{i}_{k}") == t for k in range(8)) if val(f"shift_{i}") == 1 else 0
        elif kind == "g":
            t = int(rest[1])
            full[vi] = int(val(f"c{i}") == t and val(f"select_choice_{i}") == 0)
    bad = []
    for terms, lo, hi, enf, tag in B.rows:
        if any(full[e] == 0 for e in enf):
            continue
        s = sum(full[v] * k for v, k in terms)
        if not lo <= s <= hi:
            bad.append((tag, s, lo, hi))
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("add")
    a1.add_argument("model")
    a1.add_argument("sched")
    a1.add_argument("out")
    a1.add_argument("--horizon", type=int, help="literals only for schedules of makespan <= H (H = a known schedule's)")
    a2 = sub.add_parser("check")
    a2.add_argument("model")
    a2.add_argument("sched")
    a2.add_argument("solution", help="JSON list of values for the model's variables")
    a2.add_argument("--horizon", type=int)
    a = ap.parse_args(argv)
    m = load(a.model)
    d = json.loads(Path(a.sched).read_text())
    B = build(m, d, horizon=a.horizon)
    tags = collections.Counter(r[4] for r in B.rows)
    print(f"added {len(B.vars)} variables, {len(B.rows)} constraints: {dict(tags)}")
    if a.cmd == "add":
        Path(a.out).write_bytes(add_to_proto(m, B).SerializeToString())
        print(f"wrote {a.out}")
    else:
        bad = check(m, B, json.loads(Path(a.solution).read_text()))
        print(f"violated rows: {len(bad)}" + (f" e.g. {bad[:5]}" if bad else ""))
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
