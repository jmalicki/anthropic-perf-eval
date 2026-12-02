"""Tail-window splice: apply the hash-tail fold (R28) to a finished kernel and re-solve its tail.

The production `hash-tail-fold` transform changes the SSA, and the greedy then schedules the
whole program differently (+-1 cycle of noise at 16 rounds). This script isolates the fold's
own effect on a fixed calendar:

1. Lift the kernel (scripts/kernel_lift.py: exact scratch RAW/WAR/WAW per word, Z3 memory
   edges).
2. Find restore sites at the scratch level: a VALU `x = L ^ K` where K holds C5 in every lane,
   L was written by a VALU `L = E ^ U`, U by a VALU `U = E >> 16`, and the value in L is read
   by x only. With `--fold`, rewrite in place: the L op becomes `L = E ^ K` and x becomes
   `x = L ^ U` (R28; same slots, same cycles, so the kernel is unchanged as a sequential
   program up to the fold), then re-lift.
3. Keep every op issued before cycle T fixed and minimise the makespan of the rest with
   CP-SAT over the lifted edges and the slot limits (no engine changes).
4. Emit the kernel, replay it on both header layouts for four seeds with the protected memory
   frame (scripts/research/graded_root_prefixes.check_frame).

    uv run python -m scripts.research.tail_window_fold KERNEL --start T [--fold] [--out K.json]

Run once without `--fold` (control: is the incumbent tail already optimal for its own ops?)
and once with it. The result is a spliced kernel with the folded tail, checked by replay and
the frozen harness; it has no SSA program of its own, so no kernel_dataflow proof.
"""

from __future__ import annotations

import argparse
import collections
import json
import random

from ortools.sat.python import cp_model

from scripts.kernel_lift import CAP, check_schedule, lift
from scripts.research.graded_root_prefixes import check_frame
from upstream.tests import frozen_problem as fp

C5 = fp.HASH_STAGES[5][1]


def trace_values(bundles, seed=123):
    """Per (cycle, engine, slot index): the operand vectors each VALU slot read, on one input."""
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    seen = {}

    class M(fp.Machine):
        def step(self, instr, core):
            for i, slot in enumerate(instr.get("valu", ())):
                if slot[0] in ("^", ">>"):
                    seen[(self.cycle, i)] = [core.scratch[a : a + 8] for a in slot[2:4]]
            super().step(instr, core)

    m = M(mem, bundles, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    return seen


def find_sites(lk, bundles):
    """Scratch-level restore sites `x = L ^ K`, `L = E ^ U`, `U = E >> 16` (one input traced)."""
    values = trace_values(bundles)
    slot_pos = {}
    counter = collections.Counter()
    for op in lk.ops:
        slot_pos[op.index] = counter[(op.cycle, op.engine)]
        counter[(op.cycle, op.engine)] += 1
    preds, succs = collections.defaultdict(set), collections.defaultdict(set)
    for s, d in lk.raw:
        preds[d].add(s)
        succs[s].add(d)
    ops = lk.ops
    sites = []
    for x in ops:
        if x.engine != "valu" or x.slot[0] != "^":
            continue
        vals = values.get((x.cycle, slot_pos[x.index]))
        if vals is None:
            continue
        a, b = x.slot[2], x.slot[3]
        for l_addr, k_addr, k_val in ((a, b, vals[1]), (b, a, vals[0])):
            if k_val != [C5] * 8:
                continue
            lp = [p for p in preds[x.index] if ops[p].writes and ops[p].writes[0] == l_addr]
            if len(lp) != 1 or ops[lp[0]].engine != "valu" or ops[lp[0]].slot[0] != "^":
                continue
            L = ops[lp[0]]
            for e_addr, u_addr in ((L.slot[2], L.slot[3]), (L.slot[3], L.slot[2])):
                up = [p for p in preds[L.index] if ops[p].writes and ops[p].writes[0] == u_addr]
                if len(up) != 1:
                    continue
                U = ops[up[0]]
                if (
                    U.engine == "valu"
                    and U.slot[0] == ">>"
                    and U.slot[2] == e_addr
                    and values.get((U.cycle, slot_pos[U.index]), [None, None])[1] == [16] * 8
                    and succs[L.index] == {x.index}
                ):
                    ep = [p for p in preds[U.index] if ops[p].writes and ops[p].writes[0] == e_addr]
                    sites.append(
                        dict(
                            x=x.index,
                            L=L.index,
                            U=U.index,
                            e=e_addr,
                            u=u_addr,
                            k=k_addr,
                            e_cycle=ops[ep[0]].cycle if len(ep) == 1 else U.cycle - 1,
                            readers=sorted(succs[x.index]),
                        )
                    )
                    break
            break
    return sites


def fold(bundles, lk, sites, over_capacity=False, alu_lanes=False):
    """R28 at the scratch level: f = E ^ K into a free block, L becomes f ^ U (the true word),
    x is deleted and its readers (stores) read L's block. Returns (bundles, sites applied)."""
    ops = lk.ops
    out = json.loads(json.dumps(bundles))
    access = collections.defaultdict(list)  # word -> [(cycle, "r"/"w")]
    for o in ops:
        for w in o.reads:
            access[w].append((o.cycle, "r"))
        for w in o.writes:
            access[w].append((o.cycle, "w"))
    valu_used = collections.Counter(o.cycle for o in ops if o.engine == "valu")
    alu_used = collections.Counter(o.cycle for o in ops if o.engine == "alu")
    taken = []  # (block, first cycle, last cycle) of blocks given to f

    def block_free(base, lo, hi):
        for w in range(base, base + 8):
            later = sorted(c for c, kind in access[w] if c > hi)
            if any(lo <= c <= hi for c, _ in access[w]):
                return False
            if later and any(c == later[0] and kind == "r" for c, kind in access[w]):
                return False  # the next use after the block's life must not read the old value
        return all(not (b < base + 8 and base < b + 8 and lo <= h and l2 <= hi) for b, l2, h in taken)

    delete, applied = collections.defaultdict(list), []
    for s in sites:
        x, L = ops[s["x"]], ops[s["L"]]
        readers = [ops[r] for r in s["readers"]]
        if not readers or any(r.engine != "store" or r.slot[0] != "vstore" or r.slot[2] != x.slot[1] for r in readers):
            continue
        last_read = max(r.cycle for r in readers)
        l_words = set(range(L.slot[1], L.slot[1] + 8))
        if any(L.cycle < o.cycle < last_read and o.index != x.index and l_words & set(o.writes) for o in ops):
            continue  # L's block must hold the true word until the stores read it
        placed = None
        # A free vector slot in the original calendar if there is one; else L's cycle - 1 over
        # capacity (the tail re-solve then has to find room; no in-place replay is possible).
        cands = [c for c in range(L.cycle - 1, s["e_cycle"], -1) if valu_used[c] < CAP["valu"]]
        if over_capacity:
            cands += [L.cycle - 1]
        if alu_lanes:  # f as 8 scalar XORs; the scalar ALU is nearly idle in the drain
            cands = [c for c in range(L.cycle - 1, s["e_cycle"], -1) if alu_used[c] + 8 <= CAP["alu"]] or [L.cycle - 1]
        # Prefer a block nothing touches from the fold on (no false dependencies), else any.
        dead = [
            b
            for b in range(0, fp.SCRATCH_SIZE - 7, 8)
            if all(c < min(cands) for w in range(b, b + 8) for c, _ in access[w])
        ]
        for c in cands:
            for base in dead + list(range(0, fp.SCRATCH_SIZE - 7, 8)):
                if block_free(base, c, L.cycle):
                    placed = (c, base)
                    break
            if placed:
                break
        if not placed:
            continue
        c, base = placed
        taken.append((base, c, L.cycle))
        valu_used[c] += 1
        for w in range(base, base + 8):
            access[w] += [(c, "w"), (L.cycle, "r")]
        if alu_lanes:
            out[c].setdefault("alu", []).extend(["^", base + i, s["e"] + i, s["k"] + i] for i in range(8))
            alu_used[c] += 8
        else:
            out[c].setdefault("valu", []).append(["^", base, s["e"], s["k"]])
        lpos = [i for i, sl in enumerate(out[L.cycle]["valu"]) if list(sl) == list(L.slot)]
        out[L.cycle]["valu"][lpos[0]] = ["^", L.slot[1], base, s["u"]]
        delete[x.cycle].append(list(x.slot))
        for r in readers:
            rpos = [i for i, sl in enumerate(out[r.cycle]["store"]) if list(sl) == list(r.slot)]
            out[r.cycle]["store"][rpos[0]] = ["vstore", r.slot[1], L.slot[1]]
        applied.append(s)
    for c, slots in delete.items():
        for sl in slots:
            out[c]["valu"].remove(sl)
    return out, applied


def resolve(bundles, start, time_limit):
    lk = lift(bundles)
    ops = lk.ops
    n = len(ops)
    last = max(o.cycle for o in ops)
    horizon = last + 4
    m = cp_model.CpModel()
    cyc = []
    for o in ops:
        if o.cycle < start:
            cyc.append(o.cycle)
        else:
            v = m.NewIntVar(start, horizon, f"c{o.index}")
            m.AddHint(v, o.cycle)
            cyc.append(v)
    for (s, d), lat in lk.edges.items():
        if isinstance(cyc[d], int) and isinstance(cyc[s], int):
            continue
        m.Add(cyc[d] >= cyc[s] + lat)
    by_engine = collections.defaultdict(list)
    for o in ops:
        if o.cycle >= start:
            by_engine[o.engine].append(o.index)
    for engine, idx in by_engine.items():
        ivs = [m.NewFixedSizeIntervalVar(cyc[i], 1, f"i{i}") for i in idx]
        m.AddCumulative(ivs, [1] * len(ivs), CAP[engine])
    makespan = m.NewIntVar(start, horizon + 1, "makespan")
    for i in by_engine.values():
        for k in i:
            m.Add(makespan >= cyc[k] + 1)
    m.Minimize(makespan)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"CP-SAT {solver.StatusName(status)}")
    cycles = [c if isinstance(c, int) else solver.Value(c) for c in cyc]
    bad = check_schedule(lk, cycles)
    assert not bad, bad[:5]
    new = [collections.defaultdict(list) for _ in range(max(cycles) + 1)]
    for o in ops:  # program order within a cycle and engine is kept
        new[cycles[o.index]][o.engine].append(o.slot)
    return [dict(b) for b in new], solver.StatusName(status), int(solver.BestObjectiveBound()), solver.Value(makespan)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kernel")
    ap.add_argument("--start", type=int, required=True, help="first cycle of the re-solved tail window")
    ap.add_argument("--fold", action="store_true")
    ap.add_argument(
        "--over-capacity",
        action="store_true",
        help="place a fold's new XOR over the vector slot limit when no slot is free; the re-solve fixes it",
    )
    ap.add_argument("--alu-lanes", action="store_true", help="issue each fold's new XOR as 8 scalar ALU XORs")
    ap.add_argument("--time-limit", type=float, default=60.0)
    ap.add_argument("--out")
    a = ap.parse_args()
    data = json.load(open(a.kernel))
    bundles = data["instrs"]
    lk = lift(bundles)
    sites = find_sites(lk, bundles)
    in_window = [s for s in sites if lk.ops[s["x"]].cycle >= a.start]
    print(f"restore sites: {len(sites)} ({len(in_window)} with the restore in the window)")
    if a.fold:
        # Only sites whose shift is inside the window: the new XOR must land on a movable cycle.
        bundles, applied = fold(
            bundles, lk, [s for s in sites if lk.ops[s["U"]].cycle >= a.start], a.over_capacity, a.alu_lanes
        )
        fits = all(len(b.get(e, ())) <= CAP[e] for b in bundles for e in CAP)
        same = max(r["cycles"] for r in check_frame(bundles, 16)) if fits else "n/a (over capacity)"
        print(
            f"folded {len(applied)} sites (cycles of the restores: "
            f"{sorted(lk.ops[s['x']].cycle for s in applied)}); in-place replay: {same}"
        )
    new, status, bound, makespan = resolve(bundles, a.start, a.time_limit)
    samples = check_frame(new, 16)
    cycles = max(s["cycles"] for s in samples)
    print(
        f"{'fold' if a.fold else 'control'}: window from {a.start}: CP-SAT {status}, makespan {makespan} "
        f"(bound {bound}); replay {cycles} cycles on {len(samples)} runs (both headers), frame checked"
    )
    if a.out:
        json.dump(dict(data, instrs=new), open(a.out, "w"))


if __name__ == "__main__":
    main()
