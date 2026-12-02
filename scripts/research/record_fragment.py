"""Hand-written native D5->D7 readout on 4-word records (the D5->D7 rung, deep-record-spec.md).

Interface, per lane of G groups (same as the lifted public cones): live-in R4 egress words
(lazy4, its signed offset o4 = lazy4 | ~1, the D3 bit b3, the D3 record start p3) and the
round-5 and round-6 lazy hash words; records already in memory. Outputs: the round-5, -6 and
-7 mixed words `true_{r-1} ^ node_r` of every lane. Each output is checked against the frozen
reference traversal.

Records: `[child_r ^ C5, child_l ^ C5, self ^ C5, ptr]`. D3/D5 use the lifted 864 shared table
(`verification/rewrites.py`, R34). D7 records are 4 consecutive per D5 node at the D5 record's
pointer (placement is a contract choice, priced elsewhere; the fragment takes a region).

Ops per group:
* D5: `s = vselect(b3, V1, V0)`, `p5 = FMA(s, o4, p3)`, 8 VLOADs into two overlapped streams
  (lanes 2k at E + 2k, lanes 2k+1 at O + 2k), 8 ALU XORs with word 2 (read before the next
  VLOAD of the stream lands), 8 scalar STOREs of word 3 into a bank, one VLOAD of the bank.
* D6: `b5 = lazy5 & 1`, two VSELECTs over shifted stream views, 8 ALU XORs.
* D7: `b6 = lazy6 & 1`, `digit = FMA(b5, 2, b6)`, `p7 = FMA(digit, 4, anchor)`, 8 VLOADs into
  overlapped streams, 8 ALU XORs.

The ops are emitted in a valid sequential order; CP-SAT (1 worker, <= 10 s) schedules them
over exact per-word scratch edges and per-sample memory overlap, then the frozen simulator
executes the bundles. Scratch is not reused across groups (free allocation): G > 4 runs on a
simulator with more scratch words and says so.

    uv run python -m scripts.research.record_fragment --groups 1 [--digit flow]
"""

from __future__ import annotations

from collections import defaultdict
import argparse
import json
import random

from scripts.research.deep_cone_rung import schedule
from upstream.tests import frozen_problem as fp

C5 = fp.HASH_STAGES[5][1]
MASK = (1 << 32) - 1
X, Y, V = (-60, -40), (2310, 2430), (4, 16)
D7_BASE = 7  # D7 records over the tree start (graded placement); any free region works here


def walk(seed):
    """Reference traversal: per (round, item) the lazy hash word after the round, the node index
    and value at the round, and the true state before it."""
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    idx, val = list(inputs.indices), list(inputs.values)
    lazy, node, before = {}, {}, {}
    for r in range(8):
        for i in range(256):
            n = idx[i]
            node[r, i] = n
            before[r, i] = val[i]
            h = fp.myhash(val[i] ^ tree.values[n])
            lazy[r, i] = h ^ C5
            idx[i] = 2 * n + 1 + (h & 1)
            val[i] = h
    return tree, mem, lazy, node, before


def bit(lazy_word):
    return lazy_word & 1  # 1 = left child (2n + 1), since C5 is odd


def signed(lazy_word):
    return (lazy_word | 0xFFFFFFFE) & MASK  # -(2 - b), R31


def tables(tree, lazy, node):
    """Memory words of the D3/D5 table (864 shared) and the D7 records, from the paths actually
    taken plus every other node (records are complete per level)."""
    words = {}
    d3_start, d5_start = {}, {}
    for b0 in (0, 1):
        for b1 in (0, 1):
            for b2 in (0, 1):
                n3 = 7 + 4 * (1 - b0) + 2 * (1 - b1) + (1 - b2)  # heap index of the depth-3 node
                p3 = Y[b1] + X[b0] * (b2 - 2)
                d3_start[n3] = p3
                for b3 in (0, 1):
                    for b4 in (0, 1):
                        n4 = 2 * n3 + 1 + (1 - b3)
                        n5 = 2 * n4 + 1 + (1 - b4)
                        d5_start[n5] = p3 + V[b3] * (b4 - 2)
    for n, p in list(d3_start.items()) + list(d5_start.items()):
        words[p + 0] = tree.values[2 * n + 2] ^ C5
        words[p + 1] = tree.values[2 * n + 1] ^ C5
        words[p + 2] = tree.values[n] ^ C5
    for k, (n5, p5) in enumerate(sorted(d5_start.items())):
        anchor = D7_BASE + 16 * k
        words[p5 + 3] = anchor
        for b5 in (0, 1):
            for b6 in (0, 1):
                n6 = 2 * n5 + 1 + (1 - b5)
                n7 = 2 * n6 + 1 + (1 - b6)
                p7 = anchor + 4 * (2 * b5 + b6)
                words[p7 + 0] = tree.values[2 * n7 + 2] ^ C5
                words[p7 + 1] = tree.values[2 * n7 + 1] ^ C5
                words[p7 + 2] = tree.values[n7] ^ C5
    return words, d3_start


class Alloc:
    def __init__(self, start=1):
        self.next = start

    def __call__(self, n):
        a = self.next
        self.next += n
        return a


def program(groups, digit_form, slots=None):
    """Sequential op list (one op per bundle) and the scratch layout of live-ins/outputs.

    `slots`: number of scratch blocks for the per-group temporaries (address, bits, streams,
    selects); group g uses block g % slots, so groups sharing a block are ordered by the exact
    WAR/WAW edges. Interface words (live-ins, outputs) stay per group. None: no reuse."""
    al = Alloc()
    const = {name: al(8) for name in ("V0", "V1", "ONE", "TWO", "THREE", "FOUR")}
    ops, io = [], []
    blocks = {}

    def temps(g):
        key = g if slots is None else g % slots
        if key not in blocks:
            blocks[key] = dict(vec=[al(8) for _ in range(9)], streams=[al(16) for _ in range(4)], sel=(al(8), al(16)))
        return blocks[key]

    for g in range(groups):
        L = {name: al(8) for name in ("lazy4", "o4", "b3", "p3", "lazy5", "lazy6")}
        t = temps(g)
        s, p5, b5, b6, dig, p7, anchor, extra_a, extra_b = t["vec"]
        E5, O5, E7, O7 = t["streams"]
        bank = al(8)
        bank_addr = al(1)
        x5, x6, x7 = al(8), al(8), al(8)
        sel_e, sel_o = t["sel"]  # odd view reads one word past the vector
        io.append(dict(L=L, x=(x5, x6, x7), bank=bank, bank_addr=bank_addr))
        ops.append(("flow", ["vselect", s, L["b3"], const["V1"], const["V0"]]))
        ops.append(("valu", ["multiply_add", p5, s, L["o4"], L["p3"]]))
        for k in range(4):
            for parity, stream in ((0, E5), (1, O5)):
                lane = 2 * k + parity
                dest = stream + 2 * k
                ops.append(("load", ["vload", dest, p5 + lane]))
                ops.append(("alu", ["^", x5 + lane, L["lazy4"] + lane, dest + 2]))
                ops.append(("store", ["store", bank_addr, dest + 3]))  # address patched per lane below
        ops.append(("load", ["vload", anchor, bank_addr]))
        ops.append(("valu", ["&", b5, L["lazy5"], const["ONE"]]))
        ops.append(("flow", ["vselect", sel_e, b5, E5 + 1, E5]))
        ops.append(("flow", ["vselect", sel_o, b5 + 1, O5 + 1, O5]))
        for lane in range(8):
            src = (sel_e if lane % 2 == 0 else sel_o) + 2 * (lane // 2)
            ops.append(("alu", ["^", x6 + lane, L["lazy5"] + lane, src]))
        ops.append(("valu", ["&", b6, L["lazy6"], const["ONE"]]))
        if digit_form == "flow2":  # the 864's form: a = sel(b6, 3, 2); digit = sel(b5, a, b6)
            a = extra_a
            ops.append(("flow", ["vselect", a, b6, const["THREE"], const["TWO"]]))
            ops.append(("flow", ["vselect", dig, b5, a, b6]))
        elif digit_form == "flow":
            two_b6 = extra_b
            ops.append(("valu", ["+", two_b6, b6, const["TWO"]]))
            ops.append(("flow", ["vselect", dig, b5, two_b6, b6]))
        else:
            ops.append(("valu", ["multiply_add", dig, b5, const["TWO"], b6]))
        ops.append(("valu", ["multiply_add", p7, dig, const["FOUR"], anchor]))
        for k in range(4):
            for parity, stream in ((0, E7), (1, O7)):
                lane = 2 * k + parity
                dest = stream + 2 * k
                ops.append(("load", ["vload", dest, p7 + lane]))
                ops.append(("alu", ["^", x7 + lane, L["lazy6"] + lane, dest + 2]))
    # The bank store of lane i writes bank + i: give each store its own scalar address word.
    fixed = []
    lane_of = defaultdict(int)
    for g, (eng, slot) in enumerate(ops):
        fixed.append((eng, slot))
    return const, io, fixed, al.next


def build(groups, digit_form, slots=None):
    const, io, ops, size = program(groups, digit_form, slots)
    # Per-lane bank address scalars: one extra word per lane, filled as live-ins.
    extra = size
    out, store_lane = [], defaultdict(int)
    gi = -1
    for eng, slot in ops:
        if eng == "flow" and slot[0] == "vselect" and slot[3] in (const["V1"],):
            gi += 1
        if eng == "store":
            lane = store_lane[gi]
            store_lane[gi] += 1
            addr_word = extra
            extra += 1
            io[gi].setdefault("bank_lane_addr", []).append(addr_word)
            slot = ["store", addr_word, slot[2]]
        out.append({eng: [slot]})
    return const, io, out, extra


def run(groups=1, digit_form="valu", seeds=(123, 9241), limit=10.0, slots=None):
    const, io, instrs, size = build(groups, digit_form, slots)
    scratch_size = max(fp.SCRATCH_SIZE, size)
    ops = [(t, next(iter(b)), 0) for t, b in enumerate(instrs)]
    first = True
    for seed in seeds:
        tree, mem, lazy, node, before = walk(seed)
        words, d3 = tables(tree, lazy, node)
        for a, v in words.items():
            mem[a] = v
        sc = {}
        for name, v in (("V0", V[0]), ("V1", V[1]), ("ONE", 1), ("TWO", 2), ("THREE", 3), ("FOUR", 4)):
            for i in range(8):
                sc[const[name] + i] = v & MASK
        bank_region = 2054  # Indices: disposable under values-only
        for g in range(groups):
            L = io[g]["L"]
            for i in range(8):
                item = 8 * g + i
                n3 = node[3, item]
                sc[L["lazy4"] + i] = lazy[4, item]
                sc[L["o4"] + i] = signed(lazy[4, item])
                sc[L["b3"] + i] = bit(lazy[3, item])
                sc[L["p3"] + i] = d3[n3] & MASK
                sc[L["lazy5"] + i] = lazy[5, item]
                sc[L["lazy6"] + i] = lazy[6, item]
                sc[io[g]["bank_lane_addr"][i]] = bank_region + 8 * g + i
            sc[io[g]["bank_addr"]] = bank_region + 8 * g
        if first:
            # Memory overlap by role: bank stores and the bank VLOAD of group g touch that
            # group's 8 bank words; record VLOADs touch only the record tables, which are
            # disjoint from the banks (Indices) by construction.
            touched, g = {}, -1
            for k, (t, eng, _) in enumerate(ops):
                slot = instrs[t][eng][0]
                if eng == "flow" and slot[3] == const["V1"]:
                    g += 1
                if eng == "store" or (eng == "load" and slot[2] == io[g]["bank_addr"]):
                    touched[ops[k]] = set(range(bank_region + 8 * g, bank_region + 8 * g + 8))
                elif eng == "load":
                    touched[ops[k]] = {"records"}
            cyc, span, bound, status = schedule(instrs, ops, limit, touched)
            bundles = [defaultdict(list) for _ in range(span)]
            for k, (t, eng, _) in enumerate(ops):
                bundles[cyc[k]][eng].append(instrs[t][eng][0])
            bundles = [dict(b) for b in bundles]
            first = False
        m = fp.Machine(mem, bundles, fp.DebugInfo({}), scratch_size=scratch_size)
        m.enable_pause = m.enable_debug = False
        for a, v in sc.items():
            m.cores[0].scratch[a] = v
        m.run()
        for g in range(groups):
            for r, base in zip((5, 6, 7), io[g]["x"]):
                for i in range(8):
                    item = 8 * g + i
                    want = before[r, item] ^ tree.values[node[r, item]]
                    got = m.cores[0].scratch[base + i]
                    if got != want:
                        raise AssertionError(f"seed {seed} group {g} lane {i} round {r}: {got} != {want}")
    counts = defaultdict(int)
    for b in instrs:
        for e in b:
            counts[e] += 1
    return {
        "groups": groups,
        "digit": digit_form,
        "temp_slots": slots,
        "cycles": m.cycle,
        "bound": bound,
        "cpsat": status,
        "issues": dict(counts),
        "arith_lanes": counts["alu"] + 8 * counts["valu"],
        "scratch_words": size,
        "relaxed_scratch": size > fp.SCRATCH_SIZE,
        "checked": f"every round-5/6/7 mixed word of {8 * groups} lanes vs the reference, seeds {list(seeds)}",
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--groups", type=int, default=1)
    ap.add_argument("--digit", choices=("valu", "flow", "flow2"), default="valu")
    ap.add_argument("--limit", type=float, default=10.0)
    ap.add_argument("--slots", type=int, help="scratch blocks for per-group temporaries (default: one per group)")
    a = ap.parse_args()
    print(json.dumps(run(a.groups, a.digit, limit=a.limit, slots=a.slots)))


if __name__ == "__main__":
    main()
