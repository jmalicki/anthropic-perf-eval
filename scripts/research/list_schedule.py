"""Hint generator: a cycle-by-cycle list scheduler that may put SelectChoice ops on the vector ALU.

Warm-start generator only (the result that counts is CP-SAT's). The greedy in scheduler_rs puts
every two-op SelectChoice (`select_fma_vector_ops = 2`, no precomputed delta) on flow, which
makes flow-bound graphs (Stage 1 all64: 910 flow ops) unreachable from its hint
(docs/research/cpsat-search-diagnosis.md section 2.5). This scheduler:

- releases op i at max(its ASAP in the exported model, producers' visibility): visibility is
  c + 1, c + 2 for a select on the multiply-add path (subtract at c, multiply_add at c + 1), the
  last lane + 1 for a shifted op; memory edges come from the model's `prec_mem_*` rows;
- priority: longest path to a sink (then ASAP);
- per cycle capacities load 2, store 2, flow 1, VALU 6, ALU 12; a shiftable vector op uses VALU or
  8 scalar lanes (policy `--shift valu-first|alu-first`); a SelectChoice uses flow, or VALU at c
  and c + 1 when flow is taken (`--select flow-first`) or never (`--select flow-only`);
  a ConstChoice uses load, else flow (add_imm).
- ignores scratch (valid only where scratch does not bind; checked by CP-SAT when hinted).

Writes a copy of the model whose hint is the list schedule's primary values (c, shift, lanes,
SelectChoice literal, fma_cycle); auxiliaries are left for CP-SAT to complete.

Usage:
  uv run python scripts/research/list_schedule.py MODEL.pb SCHED.json --out HINTED.pb \
      [--shift alu-first] [--select flow-first]
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, save_model, select_fma_literals  # noqa: E402

CAP = {"load": 2, "store": 2, "flow": 1, "valu": 6, "alu": 12}
MEM = re.compile(r"^prec_mem_\w+?_(\d+)_(\d+)$")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("sched")
    ap.add_argument("--out")
    ap.add_argument("--shift", choices=["valu-first", "alu-first"], default="valu-first")
    ap.add_argument("--select", choices=["flow-first", "flow-only"], default="flow-first")
    ap.add_argument("--max-fma", type=int, default=10**9, help="cap on selects placed on the vector ALU")
    ap.add_argument("--selects-first", action="store_true", help="place ready SelectChoice ops first each cycle")
    ap.add_argument("--split", action="store_true", help="allow split shifts over two cycles")
    ap.add_argument("--profile", type=int, default=0, help="print engine use per bucket of this width")
    ap.add_argument(
        "--priority",
        choices=["tail", "ref"],
        default="ref",
        help="tail: longest path to a sink; ref: the cycle in SCHED (keeps the greedy's shape)",
    )
    a = ap.parse_args()

    m = load_model(a.model)
    ops, names = index_ops(m)
    sel_lit = select_fma_literals(m)
    with open(a.sched) as f:
        ssa = json.load(f)["ssa_ops"]
    n = len(ssa)
    pos = {op["id"]: i for i, op in enumerate(ssa)}
    preds = [[(pos[d], "data") for d in (op.get("dep_ids") or []) if d in pos] for op in ssa]
    # memory edges from the model rows: c_i - c_j >= k (latency k)
    cvar = {ov.c: i for i, ov in ops.items() if ov.c is not None}
    nmem = 0
    for c in m.constraints:
        mm = MEM.match(c.name)
        if not mm or c.WhichOneof("constraint") != "linear" or len(c.linear.vars) != 2:
            continue
        (x, y), (ax, ay) = c.linear.vars, c.linear.coeffs
        if ax == 1 and ay == -1 and x in cvar and y in cvar:
            preds[cvar[x]].append((cvar[y], c.linear.domain[0]))
            nmem += 1
    cons = [[] for _ in range(n)]
    for i in range(n):
        for p, _ in preds[i]:
            cons[p].append(i)
    asap = {i: m.variables[ov.c].domain[0] for i, ov in ops.items() if ov.c is not None}
    # longest path to a sink (unit latencies) as priority
    tail = [0] * n
    order = sorted(range(n), key=lambda i: -i)
    for i in order:
        tail[i] = max((1 + tail[c] for c in cons[i]), default=0)

    def cls(i):
        op = ssa[i]
        if op["opcode"] == "select_choice" and i in sel_lit:
            return "sel"
        if op["opcode"] == "const_choice":
            return "cst"
        if ops.get(i) and ops[i].shift is not None:
            return "sh"
        return op["engine"]

    kinds = [cls(i) for i in range(n)]
    refc = [op.get("cycle") or 0 for op in ssa]
    prio = [refc[i] if a.priority == "ref" else -tail[i] for i in range(n)]
    npred = [len(p) for p in preds]
    ready_at = [asap.get(i, 0) for i in range(n)]
    visible = [None] * n
    cyc, shifted, fma = {}, {}, {}
    lanes_at = {}
    use = defaultdict(lambda: defaultdict(int))
    heap = [(prio[i], ready_at[i], i) for i in range(n) if npred[i] == 0]
    heapq.heapify(heap)
    waiting = []  # ready but not placed
    t = 0
    done = 0
    while done < n:
        # collect ops ready by t
        cand = [x for x in waiting]
        waiting = []
        while heap:
            cand.append(heapq.heappop(heap))
        cand.sort()
        if a.selects_first:
            cand.sort(key=lambda x: (kinds[x[2]] != "sel",) + x)
        placed_now = []
        for key in cand:
            _, r, i = key
            if r > t:
                waiting.append(key)
                continue
            k = kinds[i]
            u = use[t]
            ok = False
            if k in ("load", "store", "flow", "valu", "alu"):
                if u[k] < CAP[k]:
                    u[k] += 1
                    ok = True
                    vis = t + 1
            elif k == "cst":
                for e in ("load", "flow"):
                    if u[e] < CAP[e]:
                        u[e] += 1
                        ok = True
                        vis = t + 1
                        break
            elif k == "sh":
                prefs = ["alu", "valu"] if a.shift == "alu-first" else ["valu", "alu"]
                for e in prefs:
                    need = 8 if e == "alu" else 1
                    if u[e] + need <= CAP[e]:
                        u[e] += need
                        shifted[i] = e == "alu"
                        if e == "alu":
                            lanes_at[i] = [t] * 8
                        ok = True
                        vis = t + 1
                        break
                if not ok and a.split:
                    # split shift: the free scalar lanes of this cycle, the rest in the next
                    f = CAP["alu"] - u["alu"]
                    if 0 < f < 8 and use[t + 1]["alu"] + (8 - f) <= CAP["alu"]:
                        u["alu"] += f
                        use[t + 1]["alu"] += 8 - f
                        shifted[i] = True
                        lanes_at[i] = [t] * f + [t + 1] * (8 - f)
                        ok = True
                        vis = t + 2
            elif k == "sel":
                if u["flow"] < 1:
                    u["flow"] += 1
                    fma[i] = False
                    ok, vis = True, t + 1
                elif (
                    a.select == "flow-first"
                    and u["valu"] < 6
                    and use[t + 1]["valu"] < 6
                    and sum(1 for v in fma.values() if v) < a.max_fma
                ):
                    u["valu"] += 1
                    use[t + 1]["valu"] += 1
                    fma[i] = True
                    ok, vis = True, t + 2
            if not ok:
                waiting.append(key)
                continue
            cyc[i] = t
            visible[i] = vis
            placed_now.append(i)
            done += 1
        for i in placed_now:
            for c in cons[i]:
                npred[c] -= 1
                if npred[c] == 0:
                    lat_ok = max(visible[p] if l == "data" else cyc[p] + l for p, l in preds[c])
                    ready_at[c] = max(ready_at[c], lat_ok, asap.get(c, 0))
                    heapq.heappush(heap, (prio[c], ready_at[c], c))
        t += 1
        if t > 100000:
            raise SystemExit("list scheduler did not terminate")
    ms = max(visible)  # makespan = last visibility (all ops' cycle + 1 at least)
    ms = max(max(lanes_at.get(i, [cyc[i]])) + 1 for i in range(n))
    nf = sum(1 for v in fma.values() if v)
    ns = sum(1 for v in shifted.values() if v)
    print(
        f"list schedule: makespan {ms}, {nf} selects on multiply_add of {len(fma)}, {ns} ops shifted, "
        f"{nmem} memory edges from the model; flow ops {sum(use[x]['flow'] for x in use)}"
    )
    # approximate live words: a value from its definer's cycle to its last reader's cycle
    with open(a.sched) as f:
        vregs = json.load(f)["vregs"]
    vsize = {v["id"]: v["size_words"] for v in vregs}
    vdef, vlast = {}, {}
    for i, op in enumerate(ssa):
        d = op.get("dest") or ""
        if d.startswith("v"):
            try:
                vdef[int(d[1:].split("_")[0])] = i
            except ValueError:
                pass
    for i, op in enumerate(ssa):
        for sv in op.get("srcs") or []:
            if isinstance(sv, dict) and "VReg" in sv:
                v = sv["VReg"]["id"]
                vlast[v] = max(vlast.get(v, -1), max(lanes_at.get(i, [cyc[i]])))
    live = defaultdict(int)
    for v, i in vdef.items():
        if v in vlast:
            for x in range(cyc[i], vlast[v]):
                live[x] += vsize.get(v, 1)
    print(f"approximate peak live words {max(live.values())} (budget 1535)")
    if a.profile:
        W = a.profile
        print(f"bucket {W}: flow/{W} valu/{6 * W} alu/{12 * W} load/{2 * W}")
        for b0 in range(0, ms, W):
            agg = defaultdict(int)
            for x in range(b0, b0 + W):
                for e, v in use[x].items():
                    agg[e] += v
            print(f"{b0:4d}: flow {agg['flow']:3d} valu {agg['valu']:4d} alu {agg['alu']:4d} load {agg['load']:3d}")
    if not a.out:
        return
    hint = {}
    for i, ov in ops.items():
        if ov.c is None or i not in cyc:
            continue
        lanes = lanes_at.get(i)
        hint[ov.c] = max(lanes) if lanes else cyc[i]
        if ov.shift is not None:
            hint[ov.shift] = int(shifted.get(i, False))
            for v, lc in zip(ov.lanes, lanes or [cyc[i]] * len(ov.lanes)):
                hint[v] = lc
        if i in sel_lit:
            lit = sel_lit[i]
            val = int(fma.get(i, False))
            if lit >= 0:
                hint[lit] = val
            else:
                hint[-lit - 1] = 1 - val
            fv = names.get(f"fma_cycle_{i}")
            if fv is not None:
                hint[fv] = cyc[i] + 1
    hint[names["makespan"]] = ms
    del m.solution_hint.vars[:]
    del m.solution_hint.values[:]
    for v in sorted(hint):
        m.solution_hint.vars.append(v)
        m.solution_hint.values.append(hint[v])
    save_model(m, a.out)
    print(f"wrote {a.out}: {len(hint)} hinted variables of {len(m.variables)}")


if __name__ == "__main__":
    main()
