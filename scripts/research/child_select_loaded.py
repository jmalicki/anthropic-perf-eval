"""NW-A loaded rung: G groups of the child-select consumer between real hash rounds.

Per group (8 lanes) and site, the program runs the chain the kernel runs:

    h2 = H(Z)                      (round 2 hash, ten ops: 4 FMAs + 6 shiftable)
    P3 = address of the d3 record  (from bits b0, b1 and the round 2 bit)
    X3 = h2 ^ root(P3)             (8 scalar root XORs)
    h3 = H(X3); d3 = h3 & 1
    Y4 = h3 ^ child(P3, d3)        (the consumer form under test)
    h4 = H(Y4)
and for two sites additionally P5 = address(P3, d3, d4), X5 = h4 ^ root(P5), h5 = H(X5),
Y6 = h5 ^ child(P5, d5), h6 = H(Y6).

Consumer forms: ``pack`` (ours: both arms XORed on the scalar ALU, one vselect), ``overlap``
(880/864: overlapping parity windows, two vselects on shifted views, one XOR per lane), ``route``
(880 R6: per lane an unconditional store of child 1 to a bank slot and a store of child 0 to a
bit-selected slot-or-dump address, one reload, one vector XOR). Address forms: ``tree`` (ours
and the 880's: 3 vselects + an FMA at R3; 2 FMAs + 1 vselect at R5), ``bilinear`` (864: 2
vselects + an FMA with the signed offset ``h | ~1`` at R3; 1 vselect + 1 FMA at R5; R31/R29).

Every shiftable vector op may run as one VALU slot or as 8 scalar ALU slots in one cycle; FMAs
and vselects may not. CP-SAT (one worker, a time cap) chooses issue cycles and shifts under the
machine's per-cycle limits; the schedule is then emitted as real bundles (one scratch region per
value, scratch size enlarged so placement is not the binding constraint), executed on the
frozen simulator and checked lane by lane against a Python oracle on random trees and inputs.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import random
import time

from upstream.tests import frozen_problem as fp

MASK = (1 << 32) - 1
C0, C1, C2, C3, C4, C5 = [s[1] for s in fp.HASH_STAGES]
CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
R6_880_DUAL = set(range(0, 5)) | set(range(8, 16))  # 880 R6 groups that keep both arms


def lazy_hash(x):
    a = (4097 * x + C0) & MASK
    s = a >> 19
    b = (a ^ C1) ^ s
    l = (33 * b + C2 + C3) & MASK
    t = (16896 * b + (C2 << 9)) & MASK
    j = l ^ t
    e = (9 * j + C4) & MASK
    return e ^ (e >> 16)


# ============================================================================
# Program builder: values, tasks and word-level dependencies
# ============================================================================


class Program:
    def __init__(self):
        self.size = {}  # value -> words
        self.consts = {}  # value -> list of words (live-in data)
        self.tasks = []  # dicts: kind, op, dest, srcs (list of (value, offset)), extra
        self.mem_edges = []  # (i, j, lag) memory ordering

    def value(self, name, words=8, data=None):
        if name in self.size:
            raise ValueError(f"value {name} defined twice")
        self.size[name] = words
        if data is not None:
            self.consts[name] = list(data) + [0] * (words - len(data))
        return name

    def add(self, kind, op, dest, *srcs, dest_off=0, **extra):
        self.tasks.append(
            dict(
                kind=kind,
                op=op,
                dest=dest,
                dest_off=dest_off,
                srcs=list(srcs),
                group=getattr(self, "cur_group", 0),
                **extra,
            )
        )
        return len(self.tasks) - 1

    # word sets per task, for dependency edges
    def words(self, i):
        t = self.tasks[i]
        vec = t["kind"] in ("valu", "shift", "flow") or t["op"] == "vload"
        width = 8 if vec else 1
        reads = set()
        for v, off in t["srcs"]:
            reads |= {(v, off + k) for k in range(width if not t.get("scalar_src") else 1)}
        if t["kind"] == "store":
            reads = {(t["srcs"][0][0], t["srcs"][0][1]), (t["srcs"][1][0], t["srcs"][1][1])}
            return reads, set()
        if t["op"] == "vload":
            reads = {t["srcs"][0]}
        writes = {(t["dest"], t["dest_off"] + k) for k in range(width)}
        return reads, writes

    def edges(self):
        out = set(self.mem_edges)
        last_write, readers = {}, defaultdict(list)
        for j in range(len(self.tasks)):
            reads, writes = self.words(j)
            for w in reads:
                if w in last_write:
                    out.add((last_write[w], j, 1))
            for w in writes:
                for r in readers[w]:
                    if r != j:
                        out.add((r, j, 0))
                if w in last_write:
                    out.add((last_write[w], j, 1))
            for w in reads:
                readers[w].append(j)
            for w in writes:
                last_write[w] = j
                readers[w] = []
        return sorted(out)


# ============================================================================
# The chain for one group
# ============================================================================


def hash_ops(p, x, tag, k):
    tag = f"H{tag}_"
    a = p.value(f"a{tag}")
    s = p.value(f"s{tag}")
    m = p.value(f"m{tag}")
    b = p.value(f"b{tag}")
    l = p.value(f"l{tag}")
    t = p.value(f"t{tag}")
    j = p.value(f"j{tag}")
    e = p.value(f"e{tag}")
    u = p.value(f"u{tag}")
    h = p.value(f"h{tag}")
    p.add("valu", "multiply_add", a, (x, 0), (k["4097"], 0), (k["C0"], 0))
    p.add("shift", ">>", s, (a, 0), (k["19"], 0))
    p.add("shift", "^", m, (a, 0), (k["C1"], 0))
    p.add("shift", "^", b, (m, 0), (s, 0))
    p.add("valu", "multiply_add", l, (b, 0), (k["33"], 0), (k["C23"], 0))
    p.add("valu", "multiply_add", t, (b, 0), (k["16896"], 0), (k["C2s"], 0))
    p.add("shift", "^", j, (l, 0), (t, 0))
    p.add("valu", "multiply_add", e, (j, 0), (k["9"], 0), (k["C4"], 0))
    p.add("shift", ">>", u, (e, 0), (k["16"], 0))
    p.add("shift", "^", h, (e, 0), (u, 0))
    return h


def loads_and_roots(p, form, tag, rec, hprev):
    """Record loads for 8 lanes and the 8 root XORs. Returns (X, child-access handle)."""
    X = p.value(f"X{tag}")
    if form == "overlap":
        win = {q: p.value(f"W{tag}_{q}", 16) for q in (0, 1)}
        loads = {}
        for q in (0, 1):
            for kk in range(4):
                lane = 2 * kk + q
                loads[(q, kk)] = p.add("load", "vload", win[q], (rec, lane), dest_off=2 * kk, scalar_src=True)
                p.add("alu", "^", X, (hprev, lane), (win[q], 2 * kk + 2), dest_off=lane, scalar_src=True)
        return X, ("overlap", win)
    bufs = []
    for lane in range(8):
        q = p.value(f"Q{tag}_{lane}")
        p.add("load", "vload", q, (rec, lane), scalar_src=True)
        p.add("alu", "^", X, (hprev, lane), (q, 0), dest_off=lane, scalar_src=True)
        bufs.append(q)
    return X, ("native", bufs)


def child(p, form, tag, handle, h, d, k, bank=None):
    Y = p.value(f"Y{tag}")
    if form == "overlap":
        _, win = handle
        for q in (0, 1):
            sel = p.value(f"sel{tag}_{q}", 16)
            # element 2kk of the view at win+1 is child 1 of load kk, of the view at win child 0
            p.add("flow", "vselect", sel, (d, q), (win[q], 1), (win[q], 0))
            for kk in range(4):
                lane = 2 * kk + q
                p.add("alu", "^", Y, (h, lane), (sel, 2 * kk), dest_off=lane, scalar_src=True)
        return Y
    _, bufs = handle
    if form == "pack":
        arm0, arm1 = p.value(f"A0{tag}"), p.value(f"A1{tag}")
        for lane, q in enumerate(bufs):
            p.add("alu", "^", arm0, (h, lane), (q, 1), dest_off=lane, scalar_src=True)
            p.add("alu", "^", arm1, (h, lane), (q, 2), dest_off=lane, scalar_src=True)
        p.add("flow", "vselect", Y, (d, 0), (arm1, 0), (arm0, 0))
        return Y
    if form == "route":
        slot_vec, dump_vec, bank_base = bank
        addr = p.value(f"RA{tag}")
        p.add("flow", "vselect", addr, (d, 0), (dump_vec, 0), (slot_vec, 0))
        firsts = []
        for lane, q in enumerate(bufs):
            firsts.append(p.add("store", "store", None, (slot_vec, lane), (q, 2)))
        seconds = []
        for lane, q in enumerate(bufs):
            seconds.append(p.add("store", "store", None, (addr, lane), (q, 1)))
            p.mem_edges.append((firsts[lane], seconds[-1], 1))
        C = p.value(f"C{tag}")
        bank_ptr = p.value(f"BP{tag}", 1, [bank_base])
        reload = p.add("load", "vload", C, (bank_ptr, 0), scalar_src=True)
        for i in firsts + seconds:
            p.mem_edges.append((i, reload, 1))
        p.add("shift", "^", Y, (h, 0), (C, 0))
        return Y
    raise ValueError(form)


def build(groups, sites, addr_form, forms, seed=0, flow_background=0, store_background=0):
    """forms: {round: callable(group) -> 'pack' | 'overlap' | 'route'}. Returns (program, memory,
    expected outputs per group, output value names)."""
    rng = random.Random(seed)
    p = Program()
    k = {
        name: p.value(f"K{name}", 8, [val] * 8)
        for name, val in (
            ("4097", 4097),
            ("C0", C0),
            ("19", 19),
            ("C1", C1),
            ("33", 33),
            ("C23", (C2 + C3) & MASK),
            ("16896", 16896),
            ("C2s", (C2 << 9) & MASK),
            ("9", 9),
            ("C4", C4),
            ("16", 16),
            ("one", 1),
            ("notone", 0xFFFFFFFE),
        )
    }
    mem = [0] * 16384
    # tables: d3 records (8) and d5 records (32), random node words
    nodes3 = [[rng.getrandbits(32) for _ in range(3)] for _ in range(8)]  # root, child0, child1
    nodes5 = [[rng.getrandbits(32) for _ in range(3)] for _ in range(32)]
    base3, base5, bank0, dump = 64, 1024, 4096, 6000
    if addr_form == "tree":
        addr3 = {i: base3 + 3 * i for i in range(8)}
        addr5 = {i: base5 + 3 * i for i in range(32)}
    else:
        c_b1, a_b0 = (base3, base3 + 30), (3, 9)  # P3 = C_b1 + a_b0 * (2 - d2)
        addr3 = {
            4 * b0 + 2 * b1 + d2: c_b1[b1] + a_b0[b0] * (2 - d2) for b0 in (0, 1) for b1 in (0, 1) for d2 in (0, 1)
        }
        s_d3 = (64, 192)  # P5 = P3 + s_d3 * (2 - d4)
        addr5 = {
            4 * i3 + 2 * d3 + d4: addr3[i3] + base5 + s_d3[d3] * (2 - d4)
            for i3 in range(8)
            for d3 in (0, 1)
            for d4 in (0, 1)
        }
    order = {"overlap": (1, 2, 0)}  # child-first: [c0, c1, root]
    for table, addrs, rnd in ((nodes3, addr3, 4), (nodes5, addr5, 6)):
        for i, (root, c0, c1) in enumerate(table):
            vals = {"root": root, "c0": c0, "c1": c1}
            # every group shares one table; its word order must suit every consumer of that round
            forms_here = {forms[rnd](g) for g in range(groups)} if rnd in forms else {"pack"}
            if len(forms_here & {"overlap"}) and len(forms_here - {"overlap"}):
                raise ValueError("one table cannot serve both word orders in this harness")
            words = [c0, c1, root] if "overlap" in forms_here else [root, c0, c1]
            mem[addrs[i] : addrs[i] + 3] = words
    expected, outputs = {}, {}
    for g in range(groups):
        Z = [rng.getrandbits(32) for _ in range(8)]
        b0 = [rng.randrange(2) for _ in range(8)]
        b1 = [rng.randrange(2) for _ in range(8)]
        z, vb0, vb1 = p.value(f"Z{g}", 8, Z), p.value(f"b0_{g}", 8, b0), p.value(f"b1_{g}", 8, b1)
        p.group_first = getattr(p, "group_first", []) + [len(p.tasks)]
        p.cur_group = g
        h1 = hash_ops(p, z, f"1_{g}", k)  # round 1: a cached level, no loads (its selects are not modelled)
        h2 = hash_ops(p, h1, f"2_{g}", k)
        if addr_form == "tree":
            d2 = p.value(f"d2_{g}")
            p.add("shift", "&", d2, (h2, 0), (k["one"], 0))
            leaves = {i: p.value(f"L3_{g}_{i}", 8, [base3 + 3 * 2 * i] * 8) for i in range(4)}  # 2*(2b0+b1)
            lo = p.value(f"t0_{g}")
            hi = p.value(f"t1_{g}")
            top = p.value(f"t2_{g}")
            p.add("flow", "vselect", lo, (vb1, 0), (leaves[1], 0), (leaves[0], 0))
            p.add("flow", "vselect", hi, (vb1, 0), (leaves[3], 0), (leaves[2], 0))
            p.add("flow", "vselect", top, (vb0, 0), (hi, 0), (lo, 0))
            three = p.value(f"K3_{g}", 8, [3] * 8)
            P3 = p.value(f"P3_{g}")
            p.add("valu", "multiply_add", P3, (d2, 0), (three, 0), (top, 0))
        else:
            o2 = p.value(f"o2_{g}")
            p.add("shift", "|", o2, (h2, 0), (k["notone"], 0))
            cv = p.value(f"cv_{g}")
            av = p.value(f"av_{g}")
            cc = (p.value(f"C0v_{g}", 8, [c_b1[0]] * 8), p.value(f"C1v_{g}", 8, [c_b1[1]] * 8))
            aa = (p.value(f"A0v_{g}", 8, [(-a_b0[0]) & MASK] * 8), p.value(f"A1v_{g}", 8, [(-a_b0[1]) & MASK] * 8))
            p.add("flow", "vselect", cv, (vb1, 0), (cc[1], 0), (cc[0], 0))
            p.add("flow", "vselect", av, (vb0, 0), (aa[1], 0), (aa[0], 0))
            P3 = p.value(f"P3_{g}")
            p.add("valu", "multiply_add", P3, (av, 0), (o2, 0), (cv, 0))
        f4 = forms[4](g)
        X3, handle = loads_and_roots(p, f4, f"3_{g}", P3, h2)
        h3 = hash_ops(p, X3, f"3_{g}", k)
        d3 = p.value(f"d3_{g}", 16)
        p.add("shift", "&", d3, (h3, 0), (k["one"], 0))
        Y4 = child(p, f4, f"4_{g}", handle, h3, d3, k)
        h4 = hash_ops(p, Y4, f"4_{g}", k)
        out = h4
        # oracle
        exp = []
        for i in range(8):
            v2 = lazy_hash(lazy_hash(Z[i]))
            dd2 = v2 & 1
            i3 = 4 * b0[i] + 2 * b1[i] + dd2
            v3 = lazy_hash(v2 ^ nodes3[i3][0])
            dd3 = v3 & 1
            v4 = lazy_hash(v3 ^ nodes3[i3][1 + dd3])
            if sites == 2:
                dd4 = v4 & 1
                i5 = 4 * i3 + 2 * dd3 + dd4
                v5 = lazy_hash(v4 ^ nodes5[i5][0])
                dd5 = v5 & 1
                v4 = lazy_hash(v5 ^ nodes5[i5][1 + dd5])
            exp.append(v4)
        if sites == 2:
            if addr_form == "tree":
                d4 = p.value(f"d4_{g}")
                p.add("shift", "&", d4, (h4, 0), (k["one"], 0))
                delta = (base5 - 4 * base3) & MASK
                sel5 = p.value(f"s5_{g}")
                p.add(
                    "flow",
                    "vselect",
                    sel5,
                    (d3, 0),
                    (p.value(f"D1_{g}", 8, [(delta + 6) & MASK] * 8), 0),
                    (p.value(f"D0_{g}", 8, [delta] * 8), 0),
                )
                t5 = p.value(f"t5_{g}")
                p.add("valu", "multiply_add", t5, (P3, 0), (p.value(f"K4_{g}", 8, [4] * 8), 0), (sel5, 0))
                P5 = p.value(f"P5_{g}")
                p.add("valu", "multiply_add", P5, (d4, 0), (three, 0), (t5, 0))
            else:
                o4 = p.value(f"o4_{g}")
                p.add("shift", "|", o4, (h4, 0), (k["notone"], 0))
                sv = p.value(f"sv5_{g}")
                p.add(
                    "flow",
                    "vselect",
                    sv,
                    (d3, 0),
                    (p.value(f"S1_{g}", 8, [(-s_d3[1]) & MASK] * 8), 0),
                    (p.value(f"S0_{g}", 8, [(-s_d3[0]) & MASK] * 8), 0),
                )
                P3b = p.value(f"P3b_{g}")
                p.add("shift", "+", P3b, (P3, 0), (p.value(f"B5_{g}", 8, [base5] * 8), 0))
                P5 = p.value(f"P5_{g}")
                p.add("valu", "multiply_add", P5, (sv, 0), (o4, 0), (P3b, 0))
            f6 = forms[6](g)
            X5, handle5 = loads_and_roots(p, "overlap" if f6 == "overlap" else "native", f"5_{g}", P5, h4)
            h5 = hash_ops(p, X5, f"5_{g}", k)
            d5 = p.value(f"d5_{g}", 16)
            p.add("shift", "&", d5, (h5, 0), (k["one"], 0))
            bank = None
            if f6 == "route":
                slot = p.value(f"slot_{g}", 8, [bank0 + 8 * g + i for i in range(8)])
                dumpv = p.value(f"dump_{g}", 8, [dump] * 8)
                bank = (slot, dumpv, bank0 + 8 * g)
            Y6 = child(p, f6, f"6_{g}", handle5, h5, d5, k, bank)
            out = hash_ops(p, Y6, f"6_{g}", k)
        for f in range(store_background):
            # stands for the rest of the kernel's STORE demand (the R7 grandchild bank, outputs)
            p.add("store", "store", None, (p.value(f"sa_{g}_{f}", 1, [7000 + 64 * g + f]), 0), (z, f % 8))
        for f in range(flow_background):
            # stands for the rest of the kernel's flow (cached-level and other address selects)
            p.add("flow", "vselect", p.value(f"bg_{g}_{f}"), (vb0, 0), (z, 0), (vb1, 0))
        expected[g] = exp
        outputs[g] = out
    return p, mem, expected, outputs


# ============================================================================
# Schedule, emit, execute
# ============================================================================


def list_schedule(p, edges, stagger=4):
    """Critical-path list scheduler: the primal (and CP-SAT hint). Shiftable ops go to the VALU
    while it has room, else to 8 free scalar ALU slots."""
    n = len(p.tasks)
    succ, preds = defaultdict(list), defaultdict(list)
    for i, j, lag in edges:
        succ[i].append((j, lag))
        preds[j].append((i, lag))
    head = [0] * n
    for j in range(n):
        head[j] = max((head[i] + lag for i, lag in preds[j]), default=0)
    key = [head[i] + stagger * p.tasks[i]["group"] for i in range(n)]
    t, shifted = [None] * n, set()
    remaining = set(range(n))
    cycle = 0
    while remaining:
        used = defaultdict(int)
        ready = sorted(
            (i for i in remaining if all(t[q] is not None and t[q] + lag <= cycle for q, lag in preds[i])),
            key=lambda i: (key[i], i),
        )
        placed = []
        for i in ready:
            kind = p.tasks[i]["kind"]
            # zero-lag predecessors placed in this same cycle are fine; unplaced ones are not
            if kind == "shift":
                if used["valu"] < CAPS["valu"]:
                    used["valu"] += 1
                elif used["alu"] + 8 <= CAPS["alu"]:
                    used["alu"] += 8
                    shifted.add(i)
                else:
                    continue
            else:
                if used[kind] >= CAPS[kind]:
                    continue
                used[kind] += 1
            t[i] = cycle
            placed.append(i)
        remaining.difference_update(placed)
        cycle += 1
    return t, shifted


def static_floor(p, edges):
    """Capacity and critical-path floor of this op graph (shift choices free)."""
    count = defaultdict(int)
    for task in p.tasks:
        count[task["kind"]] += 1
    lanes = count["alu"] + 8 * (count["valu"] + count["shift"])
    n = len(p.tasks)
    head = [0] * n
    for i, j, lag in sorted(edges, key=lambda e: e[0]):
        pass
    order = range(n)
    longest = [1] * n
    preds = defaultdict(list)
    for i, j, lag in edges:
        preds[j].append((i, lag))
    for j in order:
        for i, lag in preds[j]:
            longest[j] = max(longest[j], longest[i] + lag)
    succ = defaultdict(list)
    for i, j, lag in edges:
        succ[i].append((j, lag))
    tail = [1] * n
    for i in range(n - 1, -1, -1):
        tail[i] = max((lag + tail[j] for j, lag in succ[i]), default=1)
    head = [x - 1 for x in longest]
    floors = {"lanes": -(-lanes // 60), "path": max(longest)}
    for kind, cap in (("valu", 6), ("flow", 1), ("load", 2), ("store", 2)):
        members = [i for i, task in enumerate(p.tasks) if task["kind"] == kind]
        if members:
            # every op of this engine issues in [min head, end - min tail]
            floors[kind] = min(head[i] for i in members) + -(-len(members) // cap) + min(tail[i] for i in members) - 1
    return max(floors.values()), floors


def schedule(p, seconds=10.0, horizon=None, symmetric=False):
    """CP-SAT over issue cycles and shift choices. ``symmetric``: every group has the same op graph
    and constants up to data, so ordering the groups' first ops removes only relabellings."""
    edges = p.edges()
    n = len(p.tasks)
    horizon = horizon or 4 * n
    from ortools.sat.python import cp_model  # lazily: never in a process with scheduler_rs

    m = cp_model.CpModel()
    t = [m.NewIntVar(0, horizon, f"t{i}") for i in range(n)]
    shift = {}
    per = defaultdict(lambda: ([], []))
    for i, task in enumerate(p.tasks):
        if task["kind"] == "shift":
            s = m.NewBoolVar(f"s{i}")
            shift[i] = s
            per["valu"][0].append(m.NewOptionalFixedSizeIntervalVar(t[i], 1, s.Not(), f"v{i}"))
            per["valu"][1].append(1)
            per["alu"][0].append(m.NewOptionalFixedSizeIntervalVar(t[i], 1, s, f"a{i}"))
            per["alu"][1].append(8)
        else:
            eng = {"valu": "valu", "alu": "alu", "load": "load", "store": "store", "flow": "flow"}[task["kind"]]
            per[eng][0].append(m.NewFixedSizeIntervalVar(t[i], 1, f"i{i}"))
            per[eng][1].append(1)
    for eng, (iv, dem) in per.items():
        m.AddCumulative(iv, dem, CAPS[eng])
    for i, j, lag in edges:
        m.Add(t[j] >= t[i] + lag)
    end = m.NewIntVar(0, horizon + 1, "end")
    for x in t:
        m.Add(end >= x + 1)
    # redundant pooled-lane row: ALU lanes + 8 * VALU slots <= 60 per cycle, over the whole run
    lanes = sum(
        8 if task["kind"] in ("valu", "shift") else 1 for task in p.tasks if task["kind"] in ("valu", "shift", "alu")
    )
    m.Add(60 * end >= lanes)
    if symmetric:
        firsts = p.group_first
        for a, b in zip(firsts, firsts[1:]):
            m.Add(t[a] <= t[b])
    m.Minimize(end)
    best = None
    for stagger in (0, 2, 3, 4, 5, 6, 8):
        cand = list_schedule(p, edges, stagger)
        if best is None or max(cand[0]) < max(best[0]):
            best = cand
    g_t, g_shift = best
    for i, x in enumerate(t):
        m.AddHint(x, g_t[i])
    for i, sv in shift.items():
        m.AddHint(sv, i in g_shift)
    m.AddHint(end, max(g_t) + 1)
    floor, floors = static_floor(p, edges)
    m.Add(end >= floor)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.random_seed = 0
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(solver.StatusName(status))
    if solver.Value(end) > max(g_t) + 1:  # never worse than the list schedule
        return {
            "status": "LIST",
            "cycles": max(g_t) + 1,
            "bound": max(floor, int(solver.BestObjectiveBound())),
            "times": g_t,
            "shifted": g_shift,
            "lanes": lanes,
            "floors": floors,
        }
    return {
        "floors": floors,
        "status": solver.StatusName(status),
        "cycles": solver.Value(end),
        "bound": int(solver.BestObjectiveBound()),
        "times": [solver.Value(x) for x in t],
        "shifted": {i for i, s in shift.items() if solver.Value(s)},
        "lanes": lanes,
    }


def emit_and_run(p, mem, expected, outputs, sol):
    base, addr = 1, {}
    for v, size in p.size.items():
        addr[v] = base
        base += size
    scratch = [0] * (base + 16)
    for v, data in p.consts.items():
        scratch[addr[v] : addr[v] + len(data)] = data
    code = [defaultdict(list) for _ in range(sol["cycles"])]  # cycles = last issue + 1
    issues = defaultdict(int)
    for i, task in enumerate(p.tasks):
        at = sol["times"][i]
        d = addr[task["dest"]] + task["dest_off"] if task["dest"] else None
        srcs = [addr[v] + off for v, off in task["srcs"]]
        kind = task["kind"]
        if kind == "shift" and i in sol["shifted"]:
            lanes_at = sol.get("lane_times", {}).get(i, [at] * 8)
            for lane in range(8):
                code[lanes_at[lane]]["alu"].append([task["op"], d + lane] + [s + lane for s in srcs])
            issues["alu"] += 8
            continue
        if kind == "store":
            code[at]["store"].append(["store", srcs[0], srcs[1]])
        elif kind == "load":
            code[at]["load"].append(["vload", d, srcs[0]])
        elif kind == "flow":
            code[at]["flow"].append(["vselect", d] + srcs)
        elif kind in ("valu", "shift"):
            code[at]["valu"].append([task["op"], d] + srcs)
        else:
            code[at]["alu"].append([task["op"], d] + srcs)
        issues["valu" if kind == "shift" else kind] += 1
    bundles = [dict(b) for b in code]
    machine = fp.Machine(list(mem), bundles, fp.DebugInfo({}), scratch_size=len(scratch))
    machine.cores[0].scratch[:] = scratch
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    got = machine.cores[0].scratch
    for g, out in outputs.items():
        vals = got[addr[out] : addr[out] + 8]
        if vals != expected[g]:
            raise AssertionError(f"group {g}: {vals} != {expected[g]}")
    return machine.cycle, {e: issues[e] for e in CAPS}, base, bundles


PROGRAMS = {
    # name: (address form, {round: group -> consumer form})
    "native-today": ("tree", {4: lambda g: "pack", 6: lambda g: "pack"}),
    "rewrite-overlap": ("tree", {4: lambda g: "overlap", 6: lambda g: "overlap"}),
    "rewrite-route6": ("tree", {4: lambda g: "overlap", 6: lambda g: "route"}),
    "native-route6": ("tree", {4: lambda g: "pack", 6: lambda g: "route"}),
    "864-route6": ("bilinear", {4: lambda g: "overlap", 6: lambda g: "route"}),
    "880-form": ("tree", {4: lambda g: "overlap", 6: lambda g: "pack" if g in R6_880_DUAL else "route"}),
    "864-form": ("bilinear", {4: lambda g: "overlap", 6: lambda g: "overlap"}),
}


def measure(name, groups, sites, seconds, seed=0):
    addr_form, forms = PROGRAMS[name]
    p, mem, expected, outputs = build(groups, sites, addr_form, forms, seed)
    start = time.time()
    sol = schedule(p, seconds, symmetric=name != "880-form")
    cycles, issues, scratch, _ = emit_and_run(p, mem, expected, outputs, sol)
    return {
        "floors": sol["floors"],
        "program": name,
        "groups": groups,
        "sites": sites,
        "tasks": len(p.tasks),
        "status": sol["status"],
        "cycles": cycles,
        "bound": sol["bound"],
        "lanes": issues["alu"] + 8 * issues["valu"],
        "issues": issues,
        "solve_seconds": round(time.time() - start, 1),
        "scratch_words": scratch,
        "checked": f"executed on the frozen simulator; {8 * groups} lanes equal the Python oracle",
    }


# ============================================================================
# Steady state: modulo schedule of K groups, unrolled to G groups
# ============================================================================


def modulo_pack(p, ii):
    """Exact steady state for one block of groups at initiation interval ``ii``.

    With no deadline on a block's span, precedence never prevents a residue assignment (a task can
    always wait whole periods), so ``ii`` is feasible iff the block's demand fits ``ii`` cycles per
    engine, with shiftable vector ops split into 8 scalar lanes at any cycles (as the machine
    allows). This builds such a schedule: shifted ops are chosen to balance the vector and scalar
    ALUs, then each task (each lane of a shifted op) takes the earliest cycle at or after its
    dependencies whose residue still has room. Returns (times, shifted, lane_times, span) or None.
    """
    count = defaultdict(int)
    for task in p.tasks:
        count[task["kind"]] += 1
    need_shift = max(0, count["valu"] + count["shift"] - 6 * ii)
    if (
        count["valu"] > 6 * ii
        or count["flow"] > ii
        or count["load"] > 2 * ii
        or count["store"] > 2 * ii
        or need_shift > count["shift"]
        or count["alu"] + 8 * need_shift > 12 * ii
    ):
        return None
    shiftable = [i for i, task in enumerate(p.tasks) if task["kind"] == "shift"]
    # spread the shifted ops evenly over the block
    shifted = {shiftable[(k * len(shiftable)) // need_shift] for k in range(need_shift)} if need_shift else set()
    cap = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
    used = defaultdict(int)
    preds = defaultdict(list)
    for i, j, lag in p.edges():
        preds[j].append((i, lag))
    times, lane_times = [None] * len(p.tasks), {}

    def take(engine, ready):
        t = ready
        while used[(engine, t % ii)] >= cap[engine]:
            t += 1
        used[(engine, t % ii)] += 1
        return t

    for j, task in enumerate(p.tasks):
        ready = 0
        for i, lag in preds[j]:
            # every lane of a shifted predecessor must be done (or, for a zero-lag
            # read-before-overwrite edge, issued no later than this task)
            last = max(lane_times[i]) if i in lane_times else times[i]
            ready = max(ready, last + lag)
        if j in shifted:
            lane_times[j] = [take("alu", ready) for _ in range(8)]
            times[j] = max(lane_times[j])
        else:
            engine = "valu" if task["kind"] == "shift" else task["kind"]
            times[j] = take(engine, ready)
    return times, shifted, lane_times, max(times) + 1


def demand(p):
    count = defaultdict(int)
    for task in p.tasks:
        count[task["kind"]] += 1
    lanes = count["alu"] + 8 * (count["valu"] + count["shift"])
    floor = max(-(-lanes // 60), -(-count["valu"] // 6), count["flow"], -(-count["load"] // 2), -(-count["store"] // 2))
    return {
        "lanes": lanes,
        "valu_fixed": count["valu"],
        "shiftable": count["shift"],
        "alu": count["alu"],
        "flow": count["flow"],
        "load": count["load"],
        "store": count["store"],
    }, floor


def bank_recurrence(pk, block, forms):
    """Lower bound per block when every routed group shares one bank and sink, as the compiler's
    route lowering does. A group's 16 stores take at least 8 cycles (2 per cycle). Its reload must
    follow them (RAW, lag 1), but the next group's first stores may share the reload's bundle
    (memory WAR, lag 0: the simulator reads before it writes), so each routed group adds 8."""
    routed = sum(1 for g in range(block) if forms.get(6, lambda _: None)(g) == "route")
    return routed * (16 // 2)


def steady(name, block, sites, groups_list, seconds, seed=0, flow_background=0, store_background=0, shared_bank=False):
    addr_form, forms = PROGRAMS[name]
    pk, *_ = build(block, sites, addr_form, forms, seed, flow_background, store_background)
    need, floor = demand(pk)
    recurrence = bank_recurrence(pk, block, forms) if shared_bank and sites == 2 else 0
    if recurrence > floor:
        # the executed packing below assumes a bank per group; report the shared-bank bound
        return {
            "program": name,
            "block": block,
            "sites": sites,
            "per_block": need,
            "ii_floor": floor,
            "bank_recurrence": recurrence,
            "ii": recurrence,
            "tried": [(recurrence, "shared-bank bound")],
            "unrolled": [],
            "executed": False,
        }
    ii = floor
    while (sol := modulo_pack(pk, ii)) is None:
        ii += 1
    tried = [(x, "infeasible: demand exceeds capacity") for x in range(floor, ii)] + [(ii, "packed")]
    times, shifted, lane_times, span = sol
    per_group = len(pk.tasks) // block
    rows = []
    for groups in groups_list:
        p, mem, expected, outputs = build(groups, sites, addr_form, forms, seed, flow_background, store_background)
        assert len(p.tasks) == per_group * groups
        full_t, full_s, full_lanes = [], set(), {}
        for g in range(groups):
            for o in range(per_group):
                src = (g % block) * per_group + o
                full_t.append(times[src] + ii * (g // block))
                if src in shifted:
                    full_s.add(g * per_group + o)
                    full_lanes[g * per_group + o] = [x + ii * (g // block) for x in lane_times[src]]
        last = max(max(full_t), max((max(v) for v in full_lanes.values()), default=0))
        cycles, issues, _, code = emit_and_run(
            p,
            mem,
            expected,
            outputs,
            {"times": full_t, "shifted": full_s, "lane_times": full_lanes, "cycles": last + 1},
        )
        rows.append({"groups": groups, "cycles": cycles, "bundles": last + 1, "issues": issues, "code": code})
    return {
        "program": name,
        "block": block,
        "sites": sites,
        "per_block": need,
        "ii_floor": floor,
        "tried": tried,
        "ii": ii,
        "block_span": span,
        "unrolled": rows,
        "executed": True,
    }


def marginal(name, sites, flow_background, block=8, groups=32, store_background=0, shared_bank=False):
    """Executed cycles per extra block of ``block`` groups in steady state: the executed length of
    ``groups`` minus that of ``groups - block`` (both unrolled from one exact modulo packing and
    checked against the oracle), with the per-block issue counts."""
    r = steady(
        name,
        block,
        sites,
        [groups - block, groups],
        10.0,
        flow_background=flow_background,
        store_background=store_background,
        shared_bank=shared_bank,
    )
    if not r["executed"]:
        return {
            "ii": r["ii"],
            "ii_floor": r["ii_floor"],
            "marginal": r["ii"],
            "per_block": r["per_block"],
            "executed": {},
            "checked": f"shared-bank recurrence bound {r['bank_recurrence']} per block (arithmetic; not executed)",
        }
    small, big = r["unrolled"]
    # program length in bundles (the simulator does not count empty bundles, which a period can contain)
    return {
        "ii": r["ii"],
        "ii_floor": r["ii_floor"],
        "marginal": big["bundles"] - small["bundles"],
        "per_block": r["per_block"],
        "executed": {u["groups"]: u["cycles"] for u in r["unrolled"]},
        "code": big["code"],
        "code_small": small["code"],
        "checked": f"unrolled {groups - block} and {groups} groups executed on the frozen simulator (its "
        f"per-bundle slot limits hold for overlapping blocks), every lane equal to the Python "
        f"oracle; cycles = bundles added per block",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--groups", type=int, nargs="+", default=[8])
    parser.add_argument("--sites", type=int, nargs="+", default=[1])
    parser.add_argument("--programs", nargs="+", default=list(PROGRAMS))
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--steady", type=int, default=0, help="modulo-schedule blocks of this many groups")
    parser.add_argument(
        "--store-background",
        type=int,
        default=0,
        help="extra stores per group standing for the rest of the kernel's STORE demand",
    )
    parser.add_argument(
        "--shared-bank",
        action="store_true",
        help="routed groups share one bank (the compiler's lowering): add the recurrence",
    )
    parser.add_argument(
        "--flow-background",
        type=int,
        default=0,
        help="extra vselects per group standing for the rest of the kernel's flow",
    )
    args = parser.parse_args()
    if args.steady:
        out = []
        for sites in args.sites:
            for name in args.programs:
                if name == "880-form" and sites == 2:
                    continue  # its R6 mix differs by group; not a repeating block
                if sites == 1 and name == "rewrite-route6":
                    continue
                r = steady(
                    name,
                    args.steady,
                    sites,
                    args.groups,
                    args.seconds,
                    flow_background=args.flow_background,
                    store_background=args.store_background,
                    shared_bank=args.shared_bank,
                )
                out.append(r)
                print(
                    f"{name:16} sites={sites} block={r['block']} II floor={r['ii_floor']} II={r['ii']} "
                    f"tried={r['tried']} per-block={r['per_block']} "
                    + " ".join(f"G={u['groups']}:{u['cycles']}" for u in r.get("unrolled", []))
                    + ("" if r.get("executed", True) else " [shared-bank bound, not executed]"),
                    flush=True,
                )
        print(json.dumps(out))
        return
    rows = []
    for sites in args.sites:
        for groups in args.groups:
            for name in args.programs:
                if sites == 1 and name in ("rewrite-route6",):
                    continue
                rows.append(measure(name, groups, sites, args.seconds))
                r = rows[-1]
                print(
                    f"{name:16} G={groups:2} sites={sites} tasks={r['tasks']:5} {r['status']:8} "
                    f"cycles={r['cycles']:4} bound={r['bound']:4} lanes={r['lanes']} {r['issues']} "
                    f"floors={r['floors']} ({r['solve_seconds']}s)",
                    flush=True,
                )
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
