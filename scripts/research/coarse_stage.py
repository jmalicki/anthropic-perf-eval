"""Stage C: a coarse CP-SAT model that decides the global shape of a 16-round schedule.

Design: docs/research/cpsat-search-diagnosis.md section 3. Research prototype in Python on the
scheduler JSON (op graph, engines) and the exported fine model (which ops are shiftable).

Blocks are (group, round): ops assigned to a group by `tagged_groups` and to a round by
`source_info.round`; ops of no group form one shared block per round (round None -> "setup").
Per block b: start S_b, end E_b (cycles), E_b - S_b + 1 >= its internal critical path, and
integer work per bucket and class, zero outside the buckets [S_b, E_b] overlaps:

- classes: load, store, flow (fixed), valu (non-shiftable vector ops), alu (native scalar ops),
  sh (shiftable vector ops: each goes to VALU or to 8 ALU lanes), sel (SelectChoice: flow
  vselect or `select_fma_vector_ops` VALU ops), cst (ConstChoice: load, flow add_imm, or one
  scalar ALU op for an ALU-derived encoding).
- capacity per bucket of B cycles: load <= 2B, store <= 2B, flow <= B, VALU <= 6B,
  ALU lanes <= 12B (exact counts; the per-cycle packing inside a bucket is the fine stage's).
- precedence between blocks with an edge: S_succ >= S_pred + 1 and E_succ >= E_pred + 1.
- scratch per bucket: a value read outside its defining block is live from the bucket of its
  definer's start to the bucket of its last reader block's end; values internal to a block are
  charged as the block's internal peak (measured on a reference schedule, H) in every bucket the
  block overlaps. Budget 1,535 words.

Labels: every element above is H (a plan) except the capacity counts. The coarse optimum is not
a bound unless cpsat-bounds proves the aggregation a relaxation (it is not one as written: the
precedence and scratch rows above are approximations).

Subcommands:
  embed  SCHED.json --model M.pb --bucket B   coarse quantities of a known schedule
  solve  SCHED.json --model M.pb --bucket B   solve Stage C (hinted from SCHED), write windows
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, tagged_groups  # noqa: E402


def dom_lo(v) -> int:
    return int(v.proto.domain[0])


def dom_hi(v) -> int:
    d = v.proto.domain
    return int(d[len(d) - 1])  # pybind containers in OR-Tools 9.15 do not take negative indexes


CAP = {"load": 2, "store": 2, "flow": 1, "valu": 6, "alu": 12}
BUDGET = 1535


def vreg_id(name: str | None) -> int | None:
    if not name or not name.startswith("v"):
        return None
    try:
        return int(name[1:].split("_")[0])
    except ValueError:
        return None


class Instance:
    def __init__(self, sched: dict, model_path: str | None):
        self.sched = sched
        ssa = sched["ssa_ops"]
        self.ssa = ssa
        n = len(ssa)
        shiftable = set()
        self.asap, self.alap = {}, {}
        if model_path:
            fm = load_model(model_path)
            ops, _ = index_ops(fm)
            shiftable = {i for i, ov in ops.items() if ov.shift is not None}
            for i, ov in ops.items():
                if ov.c is not None:
                    d = fm.variables[ov.c].domain
                    self.asap[i], self.alap[i] = d[0], d[-1]
        self.shiftable = shiftable
        groups = tagged_groups(ssa)
        self.block_of = []
        for i, op in enumerate(ssa):
            r = (op.get("source_info") or {}).get("round")
            g = groups.get(i)
            self.block_of.append((g if g is not None else -1, r if r is not None else -1))
        self.blocks = sorted(set(self.block_of))
        self.bidx = {b: k for k, b in enumerate(self.blocks)}
        # op class
        self.cls = []
        for i, op in enumerate(ssa):
            e, o = op["engine"], op["opcode"]
            if o == "select_choice":
                c = "sel"
            elif o == "const_choice":
                c = "cst"
            elif i in shiftable:
                c = "sh"
            else:
                c = e
            self.cls.append(c)
        pos = {op["id"]: i for i, op in enumerate(ssa)}
        self.preds = [[pos[d] for d in (op.get("dep_ids") or []) if d in pos] for op in ssa]
        # work per block and class
        self.work = defaultdict(lambda: defaultdict(int))
        self.fma_ops = defaultdict(int)
        for i in range(n):
            b = self.bidx[self.block_of[i]]
            self.work[b][self.cls[i]] += 1
            if self.cls[i] == "sel":
                self.fma_ops[b] += ssa[i].get("select_fma_vector_ops") or 1
        # internal critical path per block (unit latency)
        depth = [0] * n
        for i in range(n):  # ssa order is topological for deps (checked below)
            depth[i] = 1 + max((depth[p] for p in self.preds[i] if self.block_of[p] == self.block_of[i]), default=0)
        assert all(p < i for i in range(n) for p in self.preds[i]), "ssa_ops not in topological order"
        self.cp = defaultdict(int)
        for i in range(n):
            b = self.bidx[self.block_of[i]]
            self.cp[b] = max(self.cp[b], depth[i])
        # head (longest in-block path ending at i, 0-based) and tail (starting at i, 0-based)
        self.head = [d - 1 for d in depth]
        tail = [0] * n
        cons_in = defaultdict(list)
        for i in range(n):
            for q in self.preds[i]:
                if self.block_of[q] == self.block_of[i]:
                    cons_in[q].append(i)
        for i in reversed(range(n)):
            tail[i] = max((1 + tail[c] for c in cons_in[i]), default=0)
        self.tail = tail
        # block edges with the implied lag E_b - S_a >= head_a(p) + 1 + tail_b(i), max over edges
        self.bedges = {}
        for i in range(n):
            for p in self.preds[i]:
                a, b = self.bidx[self.block_of[p]], self.bidx[self.block_of[i]]
                if a != b:
                    lag = self.head[p] + 1 + self.tail[i]
                    if lag > self.bedges.get((a, b), -1):
                        self.bedges[(a, b)] = lag
        # values: def op, readers, size
        size = {v["id"]: v["size_words"] for v in sched["vregs"]}
        self.vdef, self.vread = {}, defaultdict(list)
        for i, op in enumerate(ssa):
            d = vreg_id(op.get("dest"))
            if d is not None:
                self.vdef[d] = i
            for s in op.get("srcs") or []:
                if isinstance(s, dict) and "VReg" in s:
                    self.vread[s["VReg"]["id"]].append(i)
        self.vsize = {v: size.get(v, 8 if self.ssa[i]["dest"].endswith("_v") else 1) for v, i in self.vdef.items()}

    # ------------------------------------------------------------------
    def embed(self, cycles: list[int], bucket: int) -> dict:
        """Coarse quantities of a schedule given as per-op cycles (ssa order)."""
        S, E = {}, {}
        for i, c in enumerate(cycles):
            b = self.bidx[self.block_of[i]]
            S[b] = min(S.get(b, c), c)
            E[b] = max(E.get(b, c), c)
        nb = max(cycles) // bucket + 1
        use = defaultdict(lambda: defaultdict(int))
        for i, c in enumerate(cycles):
            use[c // bucket][self.cls[i]] += 1
        # internal peak words per block: values defined and read only inside the block
        internal = defaultdict(lambda: defaultdict(int))
        cross = []
        for v, d in self.vdef.items():
            rs = self.vread.get(v, [])
            if not rs:
                continue
            bd = self.block_of[d]
            if all(self.block_of[r] == bd for r in rs):
                for c in range(cycles[d], max(cycles[r] for r in rs)):
                    internal[self.bidx[bd]][c] += self.vsize[v]
            else:
                cross.append((v, d, rs))
        ipeak = {b: max(ws.values()) for b, ws in internal.items()}
        return dict(S=S, E=E, nbuckets=nb, use=use, internal_peak=ipeak, cross=cross)


def cmd_embed(a) -> None:
    sched = json.load(open(a.sched))
    inst = Instance(sched, a.model)
    cycles = [op["cycle"] for op in inst.ssa]
    em = inst.embed(cycles, a.bucket)
    print(
        f"{len(inst.ssa)} ops, {len(inst.blocks)} blocks, {len(inst.bedges)} block edges, "
        f"classes { {c: sum(1 for x in inst.cls if x == c) for c in sorted(set(inst.cls))} }"
    )
    cps = sorted(inst.cp.values())
    print(f"block critical paths: min {cps[0]}, median {cps[len(cps) // 2]}, max {cps[-1]}")
    spans = sorted(em["E"][b] - em["S"][b] + 1 for b in em["S"])
    print(f"block spans in this schedule: min {spans[0]}, median {spans[len(spans) // 2]}, max {spans[-1]}")
    ip = sorted(em["internal_peak"].values())
    print(
        f"internal peak words per block: median {ip[len(ip) // 2]}, max {ip[-1]}; cross-block values {len(em['cross'])}"
    )
    # engine use per bucket from the lowered ops (shifted lanes are ALU ops there)
    eng = defaultdict(lambda: defaultdict(int))
    for op in sched["ops"]:
        eng[op["cycle"] // a.bucket][op["engine"]] += 1
    print(f"bucket {a.bucket}: VALU used / {6 * a.bucket}, ALU lanes used / {12 * a.bucket}")
    print(" ".join(f"{k}:{eng[k]['valu']}/{eng[k]['alu']}" for k in range(em["nbuckets"])))


def ref_shifts(model_path: str) -> dict[int, int]:
    """Shift decision per op index from the exported model's hint."""
    m = load_model(model_path)
    ops, _ = index_ops(m)
    hint = dict(zip(m.solution_hint.vars, m.solution_hint.values))
    return {i: hint.get(ov.shift, 0) for i, ov in ops.items() if ov.shift is not None}


def build_coarse(
    inst: Instance,
    bucket: int,
    horizon: int,
    ref_cycles: list[int],
    radius: int,
    ref_shift: dict[int, int] | None = None,
    fix_ref: bool = False,
    scratch: bool = True,
    drop: frozenset = frozenset(),
):
    """Stage C model. Block windows: the reference's block span +/- `radius` buckets (H)."""
    from ortools.sat.python import cp_model

    B = bucket
    K = (horizon + B - 1) // B
    em = inst.embed(ref_cycles, B)
    m = cp_model.CpModel()
    M = m.new_int_var(0, horizon, "makespan")
    length = []
    for k in range(K):
        # Cycles of bucket k before the makespan: min(B, max(0, M - B*k)). Stating only
        # `ln <= M - B*k` with ln >= 0 forced M >= B*(K-1), so no plan could be more than
        # B-1 cycles shorter than the horizon.
        ln = m.new_int_var(0, B, f"len_{k}")
        room = m.new_int_var(0, horizon, f"room_{k}")
        m.add_max_equality(room, [0, M - B * k])
        m.add(ln <= room)
        length.append(ln)
    S, E, o, a_, z_ = {}, {}, {}, {}, {}
    use = defaultdict(lambda: defaultdict(list))  # bucket -> engine -> [expr]
    nb = len(inst.blocks)
    for b in range(nb):
        k0 = max(0, em["S"][b] // B - radius)
        k1 = min(K - 1, em["E"][b] // B + radius)
        S[b] = m.new_int_var(k0 * B, (k1 + 1) * B - 1, f"S{b}")
        E[b] = m.new_int_var(k0 * B, (k1 + 1) * B - 1, f"E{b}")
        if "cp" not in drop:
            m.add(E[b] - S[b] + 1 >= inst.cp[b])
        m.add(E[b] <= M - 1)
        # Implied by the fine model's op domains (ASAP/ALAP, proved: D)
        mine = [i for i in range(len(inst.ssa)) if inst.bidx[inst.block_of[i]] == b and i in inst.asap]
        if mine and "asap" not in drop:
            m.add(S[b] >= min(inst.asap[i] for i in mine))
            m.add(E[b] >= max(inst.asap[i] + inst.tail[i] for i in mine))
            m.add(S[b] <= min(inst.alap[i] - inst.head[i] for i in mine))
        if fix_ref:
            m.add(S[b] == em["S"][b])
            m.add(E[b] == em["E"][b])
        else:
            m.add_hint(S[b], em["S"][b])
            m.add_hint(E[b], em["E"][b])
        ks = list(range(k0, k1 + 1))
        for k in ks:
            a = m.new_bool_var(f"a{b}_{k}")  # S_b <= end of bucket k
            z = m.new_bool_var(f"z{b}_{k}")  # E_b >= start of bucket k
            m.add(S[b] <= B * k + B - 1).only_enforce_if(a)
            m.add(S[b] >= B * k + B).only_enforce_if(~a)
            m.add(E[b] >= B * k).only_enforce_if(z)
            m.add(E[b] <= B * k - 1).only_enforce_if(~z)
            ov = m.new_bool_var(f"o{b}_{k}")
            m.add_bool_and([a, z]).only_enforce_if(ov)
            m.add_bool_or([~a, ~z]).only_enforce_if(~ov)
            a_[b, k], z_[b, k], o[b, k] = a, z, ov
        work = inst.work[b]
        ref_ops = [i for i in range(len(inst.ssa)) if inst.bidx[inst.block_of[i]] == b]
        for c, n in work.items():
            parts = {}
            for k in ks:
                w = m.new_int_var(0, n, f"w{b}_{k}_{c}")
                m.add(w == 0).only_enforce_if(~o[b, k])
                parts[k] = w
            m.add(sum(parts.values()) == n)
            ref_cnt = defaultdict(int)
            for i in ref_ops:
                if inst.cls[i] == c:
                    ref_cnt[ref_cycles[i] // B] += 1
            for k, w in parts.items():
                if fix_ref:
                    m.add(w == ref_cnt.get(k, 0))
                else:
                    m.add_hint(w, ref_cnt.get(k, 0))
            for k, w in parts.items():
                if c in ("load", "store", "flow", "valu", "alu"):
                    use[k][c].append(w)
                elif c == "sh":
                    x = m.new_int_var(0, n, f"x{b}_{k}")  # shifted to ALU
                    m.add(x <= w)
                    use[k]["valu"].append(w - x)
                    use[k]["alu"].append(8 * x)
                    if ref_shift is not None:
                        rx = sum(
                            1
                            for i in ref_ops
                            if inst.cls[i] == "sh" and ref_cycles[i] // B == k and ref_shift.get(i, 0)
                        )
                        (m.add(x == rx) if fix_ref else m.add_hint(x, rx))
                elif c == "sel":
                    kf = max(1, round(inst.fma_ops[b] / max(1, n)))
                    y = m.new_int_var(0, n, f"selv{b}_{k}")  # selects on the vector ALU
                    m.add(y <= w)
                    use[k]["flow"].append(w - y)
                    use[k]["valu"].append(kf * y)
                elif c == "cst":
                    y = m.new_int_var(0, n, f"cstf{b}_{k}")  # constants by add_imm (flow)
                    # ALU-derived encodings (N-way ConstChoice): one scalar ALU op each. Without
                    # this share a schedule that derives constants on the ALU was excluded.
                    z = m.new_int_var(0, n, f"csta{b}_{k}")
                    m.add(y + z <= w)
                    use[k]["load"].append(w - y - z)
                    use[k]["flow"].append(y)
                    use[k]["alu"].append(z)
    for k in range(K):
        for e, cap in CAP.items():
            if use[k][e] and "cap" not in drop:
                m.add(sum(use[k][e]) <= cap * length[k])
    # Op times with exact unit-latency precedence (dep_ids) inside their block's [S, E]: every
    # schedule satisfies these (latency >= 1, D); they make block windows consistent with chains.
    if "optimes" not in drop:
        T = {}
        for i in range(len(inst.ssa)):
            b = inst.bidx[inst.block_of[i]]
            lo = max(dom_lo(S[b]), inst.asap.get(i, 0))
            hi = min(dom_hi(E[b]), inst.alap.get(i, horizon - 1))
            T[i] = m.new_int_var(lo, max(lo, hi), f"t{i}")
            m.add(T[i] >= S[b])
            m.add(T[i] <= E[b])
            if fix_ref:
                m.add(T[i] == ref_cycles[i])
            else:
                m.add_hint(T[i], ref_cycles[i])
            for q in inst.preds[i]:
                m.add(T[i] >= T[q] + 1)
        # Implied by every schedule (an edge p -> i: E_b >= t_i + tail(i) >= t_p + 1 + tail(i)
    # >= S_a + head(p) + 1 + tail(i)); also E_b - S_b + 1 >= cp_b above.
    for (pa, pb), lag in inst.bedges.items():
        if "prec" not in drop:
            m.add(E[pb] - S[pa] >= lag)
    if scratch:
        # internal peaks, and cross-block values aggregated by (def block, reader blocks)
        load_k = defaultdict(list)
        for b in range(nb):
            ip = em["internal_peak"].get(b, 0)
            if ip:
                for k in range(K):
                    if (b, k) in o:
                        load_k[k].append(ip * o[b, k])
        agg = defaultdict(int)
        for v, d, rs in em["cross"]:
            bd = inst.bidx[inst.block_of[d]]
            brs = tuple(sorted({inst.bidx[inst.block_of[r]] for r in rs}))
            agg[bd, brs] += inst.vsize[v]
        const_k = defaultdict(int)
        for (bd, brs), words in agg.items():
            s_lo, s_hi = dom_lo(S[bd]), dom_hi(S[bd])
            for k in range(K):
                lo_k, hi_k = B * k, B * k + B - 1
                # started: S_bd <= hi_k
                if s_lo > hi_k:
                    continue
                sure_started = s_hi <= hi_k
                started = None if sure_started else a_[bd, k]
                # some reader block not ended before lo_k: E_br >= lo_k
                sure_reader = any(dom_lo(E[br]) >= lo_k for br in brs)
                readers = [z_[br, k] for br in brs if dom_lo(E[br]) < lo_k <= dom_hi(E[br])]
                if not sure_reader and not readers:
                    continue
                if sure_started and sure_reader:
                    const_k[k] += words
                    continue
                live = m.new_bool_var(f"live{bd}_{k}_{len(load_k[k])}")
                if sure_reader:
                    m.add_implication(started, live)  # not sure_started here
                else:
                    for r in readers:
                        if sure_started:
                            m.add_implication(r, live)
                        else:
                            m.add_bool_or([~started, ~r, live])
                load_k[k].append(words * live)
        for k in range(K):
            if load_k[k] or const_k[k]:
                m.add(sum(load_k[k]) + const_k[k] <= BUDGET)
    last = [b for b in range(nb) if inst.blocks[b][1] == max(r for _, r in inst.blocks)]
    m.minimize(M * (len(last) * horizon + 1) + sum(E[b] for b in last))
    m.add_hint(M, max(ref_cycles) + 1)
    return m, dict(S=S, E=E, M=M, K=K)


def cmd_solve(a) -> None:
    from ortools.sat.python import cp_model

    sched = json.load(open(a.sched))
    inst = Instance(sched, a.model)
    ref = [op["cycle"] for op in inst.ssa]
    shifts = ref_shifts(a.model) if a.model else None
    horizon = a.horizon or (max(ref) + 1)
    mdl, v = build_coarse(
        inst,
        a.bucket,
        horizon,
        ref,
        a.radius,
        shifts,
        fix_ref=a.check,
        scratch=not a.no_scratch,
        drop=frozenset(a.drop.split(",")) if a.drop else frozenset(),
    )
    p = mdl.proto
    print(
        f"coarse model: {len(p.variables)} vars, {len(p.constraints)} constraints, "
        f"{len(inst.blocks)} blocks, {v['K']} buckets of {a.bucket}",
        flush=True,
    )
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time = a.dtime
    s.parameters.num_workers = a.workers
    s.parameters.interleave_search = True
    s.parameters.log_search_progress = a.log
    st = s.solve(mdl)
    name = s.status_name(st)
    out = dict(
        status=name,
        bucket=a.bucket,
        radius=a.radius,
        check=a.check,
        dtime=s.deterministic_time,
        wall=s.wall_time,
        ref_makespan=max(ref) + 1,
    )
    if name in ("OPTIMAL", "FEASIBLE"):
        out.update(makespan=s.value(v["M"]))
        out["blocks"] = {str(inst.blocks[b]): [s.value(v["S"][b]), s.value(v["E"][b])] for b in v["S"]}
    print(json.dumps({k: out[k] for k in out if k != "blocks"}))
    if a.out and "blocks" in out:
        with open(a.out, "w") as f:
            json.dump(out, f)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("embed")
    e.add_argument("sched")
    e.add_argument("--model")
    e.add_argument("--bucket", type=int, default=16)
    so = sub.add_parser("solve")
    so.add_argument("sched", help="reference schedule (hint and window centre)")
    so.add_argument("--model", help="exported fine model (shiftable ops, reference shifts)")
    so.add_argument("--bucket", type=int, default=16)
    so.add_argument("--radius", type=int, default=3, help="block window: reference +/- this many buckets (H)")
    so.add_argument("--horizon", type=int)
    so.add_argument("--check", action="store_true", help="fix the coarse vars to the reference's embedding")
    so.add_argument("--no-scratch", action="store_true")
    so.add_argument("--drop", default="", help="comma list of cp,cap,prec (diagnosis)")
    so.add_argument("--dtime", type=float, default=10.0)
    so.add_argument("--workers", type=int, default=1)
    so.add_argument("--log", action="store_true")
    so.add_argument("--out")
    a = ap.parse_args()
    if a.cmd == "embed":
        cmd_embed(a)
    else:
        cmd_solve(a)


if __name__ == "__main__":
    main()
