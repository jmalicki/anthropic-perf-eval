"""Dispatch rungs: depth-3 record routing as dispatch and as select forms, all proved.

One interface, the late R14/R15 operand routing of the public 861's dispatch stages
(docs/research/public-861-dispatch.md) and of the 895's depth-3 site
(docs/research/native-dispatch/README.md):

    inputs   per group of 8 lanes: Boolean bit vectors b0, b1, b2 (key k = 4 b0 + 2 b1 + b2)
             and the lane hash words V; one pointer P; eight 3-word records in memory,
             record k at P - 3k (node, child1, child2: the 895's index-memory packets)
    outputs  per lane, in scratch: x = V ^ node[k], child1[k], child2[k]

Programs (each one is proved by verification/cfg_dataflow.py against the same spec, on
every path, for all inputs with Boolean bits):

    861-dispatch     the 861's case encoding: per lane pair one 64-way family of two-bundle
                     cases, both XORs fused into the first bundle, children copied
                     (the 861 stores them to memory for a later VLOAD; here they go to
                     scratch like every other program), targets formed by two VALU
                     multiply-adds over the key vector; table loaded by 3 VLOADs
    native-dispatch  our prototype as checked in (scripts/research/native_dispatch_pair.py
                     materialize_from_bits, reverse_records=True), relocated per group, with
                     the same table load and an 8-ALU XOR epilogue
    select-vselect   straight-line vselect trees (--cached-select bits-flow): 24 broadcasts,
                     21 vselects, one XOR
    select-mobius    straight-line multiply-adds over Mobius coefficients (--cached-select
                     mobius): 36 ALU coefficient differences, 24 broadcasts, 21 FMAs, one XOR
    native-gather    the 895's site: three vselects and one FMA form the per-lane packet
                     address P - 3k, eight VLOADs, eight scalar XORs

Constants (small integers, broadcast vectors, the 895's offset vectors P, P-6, P-12, P-18)
are resident, as in both kernels, and listed per program; the record table is charged
where a program loads it, once for all groups.

Variants: G groups (1, or 4 = the 861's 16-stage cohort) and an optional background of
independent ALU and VALU work that every program must also execute, placed into the free
slots along its executed path (in every case of a family, which is the same dynamic work)
and then in extra bundles: the "loaded" rung, where capacity binds.

Straight-line parts are list-scheduled greedily in program order; dispatch regions are laid
out by hand. Cycle counts are executed lengths proved over all paths, not bounds.

    uv run python -m scripts.research.dispatch_rungs [--groups 1 4] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from verification.cfg_dataflow import ENGINES, Spec, verify  # noqa: E402
from verification.kernel_dataflow import Terms  # noqa: E402

CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
VLEN = 8
SCRATCH = 1536
# Scratch layout (all programs fit the machine's 1,536 words; cfg_dataflow checks every operand):
#   0..175     the native prototype's own ABI (temporaries, table s32..55, outputs s64..87)
P_WORD = 590  # P; 591..593 table-load addresses
INPUT_BASE = 600  # group g: b0, b1, b2, V at 600 + 32 g + {0, 8, 16, 24}   (..727 for G = 4)
OUT_BASE = 730  # program outputs                                         (..1049)
TMP_BASE = 1050  # program temporaries, reused across groups                (..1399)
CONST_BASE = 1400  # resident constants                                     (..1462)
ONE, ONE_VEC = 1463, 1464  # background constants 1 and a vector of 1s      (..1471)
BG_ALU, BG_VALU = 1476, 1488  # background words: 12 scalars, 6 vectors, updated in place
BG_LOAD, BG_FLOW = 1472, 1474  # two words written by const loads, one by an add_imm chain
N_BG_ALU, N_BG_VALU, N_BG_LOAD = 12, 6, 2


def group_inputs(g):
    base = INPUT_BASE + 32 * g
    return {"b0": base, "b1": base + 8, "b2": base + 16, "v": base + 24}


# =============================================================================
# Scheduling helpers
# =============================================================================


def access(engine, slot):
    """(reads, writes) scratch words of one slot."""
    op = slot[0]
    vec = lambda a: list(range(a, a + VLEN))  # noqa: E731
    if engine == "alu":
        return [slot[2], slot[3]], [slot[1]]
    if engine == "valu":
        if op == "vbroadcast":
            return [slot[2]], vec(slot[1])
        if op == "multiply_add":
            return vec(slot[2]) + vec(slot[3]) + vec(slot[4]), vec(slot[1])
        return vec(slot[2]) + vec(slot[3]), vec(slot[1])
    if engine == "load":
        if op == "const":
            return [], [slot[1]]
        if op == "load":
            return [slot[2]], [slot[1]]
        if op == "vload":
            return [slot[2]], vec(slot[1])
    if engine == "flow":
        if op == "vselect":
            return vec(slot[2]) + vec(slot[3]) + vec(slot[4]), vec(slot[1])
        if op == "select":
            return [slot[2], slot[3], slot[4]], [slot[1]]
        if op == "add_imm":
            return [slot[2]], [slot[1]]
        if op == "jump_indirect":
            return [slot[1]], []
        if op in ("jump", "halt"):
            return [], []
    raise ValueError(f"{engine} {slot}")


def list_schedule(ops, bundles=None, start=0):
    """Place ops (engine, slot) in program order at their earliest legal cycle.

    RAW and WAW need the next cycle; WAR may share the cycle (reads see the old value).
    `bundles` may already hold slots (they constrain capacity only). Returns the bundles.
    """
    bundles = bundles if bundles is not None else []
    ready_write: dict[int, int] = {}
    last_read: dict[int, int] = {}
    for engine, slot in ops:
        reads, writes = access(engine, slot)
        t = start
        for r in reads:
            t = max(t, ready_write.get(r, start))
        for w in writes:
            t = max(t, ready_write.get(w, start), last_read.get(w, start))
        while True:
            while len(bundles) <= t:
                bundles.append({})
            if len(bundles[t].get(engine, ())) < CAPS[engine]:
                break
            t += 1
        bundles[t].setdefault(engine, []).append(tuple(slot))
        for r in reads:
            last_read[r] = max(last_read.get(r, start), t)
        for w in writes:
            ready_write[w] = t + 1
    return bundles


def append_jump(bundles, slot, ready):
    """Put a control slot in the last bundle (or a new one) at or after `ready`."""
    t = max(len(bundles) - 1, ready)
    while len(bundles) <= t:
        bundles.append({})
    if bundles[t].get("flow"):
        t += 1
        bundles.append({})
    bundles[t]["flow"] = [tuple(slot)]
    return bundles


def ready_cycle(bundles, words):
    """First cycle at which every word in `words` has been written."""
    t = 0
    for i, b in enumerate(bundles):
        for engine, slots in b.items():
            for slot in slots:
                if set(access(engine, slot)[1]) & set(words):
                    t = max(t, i + 1)
    return t


# =============================================================================
# Programs
# =============================================================================


@dataclass
class Program:
    name: str
    code: list[dict]
    ports: dict  # g -> {"x": [8 words], "c1": [...], "c2": [...]}
    constants: dict[int, int]
    stages: list[list[int]]  # executed path skeleton: pcs executing at each step
    tables: dict = field(default_factory=dict)
    how: str = ""
    workspace: frozenset = frozenset()  # memory words written but not observed (a may-overwrite region)
    record_fields: tuple[int, int, int] = (0, 1, 2)  # node, left child, right child


class Consts:
    def __init__(self):
        self.words: dict[int, int] = {0: 0}
        self.by_value: dict[tuple, int] = {}
        self.next = CONST_BASE

    def scalar(self, value):
        key = ("s", value % 2**32)
        if key not in self.by_value:
            self.by_value[key] = self.next
            self.words[self.next] = value % 2**32
            self.next += 1
        return self.by_value[key]

    def vector(self, values, slot=None):
        """A resident vector; with `slot`, the same words are reused (and overwritten) per slot."""
        values = tuple(v % 2**32 for v in values)
        key = ("v", values) if slot is None else ("slot", slot)
        if slot is not None and key in self.by_value:
            for i, v in enumerate(values):
                self.words[self.by_value[key] + i] = v
            return self.by_value[key]
        if key not in self.by_value:
            self.next = (self.next + 7) // 8 * 8
            self.by_value[key] = self.next
            for i, v in enumerate(values):
                self.words[self.next + i] = v
            self.next += 8
        return self.by_value[key]


def table_load(consts, table):
    """3 VLOADs of the 24 record words P-21 .. P+2 into table .. table+23 (record k at table + 21 - 3k)."""
    a0, a1, a2 = P_WORD + 1, P_WORD + 2, P_WORD + 3
    ops = [("alu", ("-", a0, P_WORD, consts.scalar(21))),
           ("alu", ("-", a1, P_WORD, consts.scalar(13))),
           ("alu", ("-", a2, P_WORD, consts.scalar(5))),
           ("load", ("vload", table, a0)), ("load", ("vload", table + 8, a1)), ("load", ("vload", table + 16, a2))]
    return ops


def record_word(table, k, f):
    return table + 21 - 3 * k + f


MEM_OUT = 4000  # child ports of 861-dispatch-store: memory words 4000 + 24 g + 3 lane + {1, 2}


def build_861_dispatch_store(groups, mem_out=MEM_OUT):
    return build_861_dispatch(groups, children="memory", mem_out=mem_out)


def build_861_dispatch(groups, children="scratch", mem_out=MEM_OUT):
    consts = Consts()
    table = TMP_BASE
    ops = table_load(consts, table)
    two_v, sixteen_v = consts.vector([2] * 8), consts.vector([16] * 8)
    keys, tvec, family_pc = {}, {}, {}
    pairs = [(g, j) for g in range(groups) for j in range(4)]
    for g in range(groups):
        inp = group_inputs(g)
        k1, k = TMP_BASE + 32 + 32 * g, TMP_BASE + 40 + 32 * g
        ops += [("valu", ("multiply_add", k1, inp["b0"], two_v, inp["b1"])),
                ("valu", ("multiply_add", k, k1, two_v, inp["b2"]))]
        keys[g] = k
    # Target of pair j (lanes 2j, 2j+1) = family base + 16 k[2j] + 2 k[2j+1]: lane 2j of
    # t = 2 k[+1] + (16 k + bases). The family bases depend on the prologue length, which
    # does not depend on them (they are resident constants): iterate once to a fixpoint.
    n_pro = 0
    while True:
        for idx, pair in enumerate(pairs):
            family_pc[pair] = n_pro + 128 * idx
        exit_pc = n_pro + 128 * len(pairs)
        target_ops = []
        for g in range(groups):
            bases = [family_pc[(g, lane // 2)] if lane % 2 == 0 else 0 for lane in range(8)]
            u, t = TMP_BASE + 48 + 32 * g, TMP_BASE + 56 + 32 * g
            target_ops += [("valu", ("multiply_add", u, keys[g], sixteen_v, consts.vector(bases, slot=g))),
                           ("valu", ("multiply_add", t, keys[g] + 1, two_v, u))]
            tvec[g] = t
        code = list_schedule(list(ops) + target_ops)
        code = append_jump(code, ("jump_indirect", tvec[0]), ready_cycle(code, [tvec[0]]))
        if len(code) == n_pro:
            break
        n_pro = len(code)
    code += [{} for _ in range(exit_pc - len(code))]
    out = OUT_BASE
    ports: dict[int, dict[str, list[int | tuple[str, int]]]] = {}
    for g in range(groups):
        ports[g] = {"x": [out + l for l in range(8)], "c1": [out + 8 + l for l in range(8)],
                    "c2": [out + 16 + l for l in range(8)]}
        if children == "memory":
            ports[g]["c1"] = [("m", mem_out + 24 * g + 3 * l + 1) for l in range(8)]
            ports[g]["c2"] = [("m", mem_out + 24 * g + 3 * l + 2) for l in range(8)]
        out += 24
    stages = [[pc] for pc in range(n_pro)]

    address_word = {}  # store addresses are resident words in the free part of the output region

    def child(port, kk, f):
        # Scratch: an ALU copy. Memory (the 861's own form): a STORE through a resident address.
        if isinstance(port, tuple):
            if port[1] not in address_word:
                address_word[port[1]] = OUT_BASE + 200 + len(address_word)
                consts.words[address_word[port[1]]] = port[1]
            return "store", ("store", address_word[port[1]], record_word(table, kk, f))
        return "alu", ("+", port, record_word(table, kk, f), 0)
    tables = {n_pro - 1: [family_pc[pairs[0]] + 2 * c for c in range(64)]}
    v_of = {g: group_inputs(g)["v"] for g in range(groups)}
    for idx, (g, j) in enumerate(pairs):
        pc0 = family_pc[(g, j)]
        la, lb = 2 * j, 2 * j + 1
        nxt = pairs[idx + 1] if idx + 1 < len(pairs) else None
        for ka in range(8):
            for kb in range(8):
                pc = pc0 + 16 * ka + 2 * kb
                p = ports[g]
                b1 = {"alu": [("^", p["x"][la], v_of[g] + la, record_word(table, ka, 0)),
                              ("^", p["x"][lb], v_of[g] + lb, record_word(table, kb, 0))]}
                for port, f in ((p["c1"][la], 1), (p["c2"][la], 2)):
                    engine, slot = child(port, ka, f)
                    b1.setdefault(engine, []).append(slot)
                if nxt is None:
                    jump = ("jump", exit_pc)
                else:
                    ng, nj = nxt
                    jump = ("jump_indirect", tvec[ng] + 2 * nj)
                b2 = {"flow": [jump]}
                for port, f in ((p["c1"][lb], 1), (p["c2"][lb], 2)):
                    engine, slot = child(port, kb, f)
                    b2.setdefault(engine, []).append(slot)
                code[pc], code[pc + 1] = b1, b2
        cases = [pc0 + 16 * ka + 2 * kb for ka in range(8) for kb in range(8)]
        stages += [cases, [c + 1 for c in cases]]
        if nxt is not None:
            tables[cases[0] + 1] = [family_pc[nxt] + 2 * c for c in range(64)]
            for c in cases:
                tables[c + 1] = tables[cases[0] + 1]
    code.append({})
    stages.append([exit_pc])
    name = "861-dispatch" if children == "scratch" else "861-dispatch-store"
    how = ("861 case encoding: 64-way family per lane pair, two-bundle cases, XORs fused"
           + ("; children stored to memory like the 861 (a later VLOAD reloads them, not charged)"
              if children == "memory" else "; children copied to scratch"))
    return Program(name, code, ports, consts.words, stages, tables, how)


def build_native_dispatch(groups):
    from scripts.research.native_dispatch_pair import materialize_from_bits

    consts = Consts()
    table = 32  # the prototype's ABI table s32..55
    pro = list_schedule(table_load(consts, table))
    code = list(pro)
    stages = [[pc] for pc in range(len(code))]
    ports = {}
    out = OUT_BASE
    for g in range(groups):
        inp = group_inputs(g)
        base_pc = len(code)
        frag = materialize_from_bits(base_pc, reverse_records=True)
        fout = out
        remap = {}
        for i in range(24):
            remap[128 + i] = inp["b0"] + i  # b0, b1, b2 contiguous in both layouts
            remap[64 + i] = fout + i
        code += [_remap(b, remap) for b in frag]
        # executed skeleton: 6 straight bundles (4 prefix + 6 key bundles = 10 incl. jump), then 4 families
        n_straight = 4 + 7
        stages += [[base_pc + i] for i in range(n_straight)]
        entries = [base_pc + n_straight + 64 * j for j in range(4)]
        stages += [[e + c for c in range(64)] for e in entries]
        ports[g] = {"x": [None] * 8, "c1": [fout + 3 * l + 1 for l in range(8)],
                    "c2": [fout + 3 * l + 2 for l in range(8)], "node": [fout + 3 * l for l in range(8)]}
        out += 24
    # epilogue: x = V ^ node
    epi = []
    for g in range(groups):
        v = group_inputs(g)["v"]
        for l in range(8):
            dest = out + l
            epi.append(("alu", ("^", dest, v + l, ports[g]["node"][l])))
            ports[g]["x"][l] = dest
        out += 8
    tail = list_schedule(epi)
    stages += [[len(code) + i] for i in range(len(tail))]
    code += tail
    return Program("native-dispatch", code, ports, consts.words, stages, {},
                   "native_dispatch_pair.materialize_from_bits as checked in, per group; table load and XOR epilogue")


def build_native_chain(groups, mem_out=MEM_OUT, *, case_origin=None, record_fields=(0, 1, 2)):
    """Native dispatch built the 861's way, with one-bundle cases (W10 stage 1).

    - The record table is loaded once (3 VLOADs) for all groups.
    - Keys and targets are vector ops ahead of the chain: K = 4 b0 + 2 b1 + b2 (two FMAs),
      U = 8 K + family bases (one FMA over a resident base vector), T = K[+1] + U (one add);
      lane 2j of T is pair j's target. No per-group constant LOADs.
    - One chain through every lane pair of every group, one rejoin.
    - A case is one bundle with both XORs (x = V ^ node), one VSTORE for each lane's
      record, and the next jump. The 861's cases take two bundles because they share
      them with other work.
    - An explicit case_origin reserves physical PC space for a retimed prologue.
    """
    root, left, right = record_fields
    if sorted(record_fields) != [0, 1, 2]:
        raise ValueError("expected the three record field offsets")
    consts = Consts()
    table = TMP_BASE
    ops = table_load(consts, table)
    two_v, eight_v = consts.vector([2] * 8), consts.vector([8] * 8)
    keys, tvec, family_pc = {}, {}, {}
    pairs = [(g, j) for g in range(groups) for j in range(4)]
    for g in range(groups):
        inp = group_inputs(g)
        k1, k = TMP_BASE + 32 + 32 * g, TMP_BASE + 40 + 32 * g
        ops += [("valu", ("multiply_add", k1, inp["b0"], two_v, inp["b1"])),
                ("valu", ("multiply_add", k, k1, two_v, inp["b2"]))]
        keys[g] = k
    n_pro = 0
    if case_origin is not None and (type(case_origin) is not int or case_origin < 0):
        raise ValueError("case_origin must be a nonnegative physical PC")
    while True:
        origin = n_pro if case_origin is None else case_origin
        for idx, pair in enumerate(pairs):
            family_pc[pair] = origin + 64 * idx
        exit_pc = origin + 64 * len(pairs)
        target_ops = []
        for g in range(groups):
            bases = [family_pc[(g, lane // 2)] if lane % 2 == 0 else 0 for lane in range(8)]
            u, t = TMP_BASE + 48 + 32 * g, TMP_BASE + 56 + 32 * g
            target_ops += [("valu", ("multiply_add", u, keys[g], eight_v, consts.vector(bases, slot=g))),
                           ("valu", ("+", t, keys[g] + 1, u))]
            tvec[g] = t
        code = list_schedule(list(ops) + target_ops)
        code = append_jump(code, ("jump_indirect", tvec[0]), ready_cycle(code, [tvec[0]]))
        if len(code) == n_pro:
            break
        n_pro = len(code)
    if n_pro > origin:
        raise ValueError("case_origin overlaps the native chain prologue")
    code += [{} for _ in range(exit_pc - len(code))]
    # Each lane has three memory words in source field order at mem_out + 24 g + 3 l.
    # One VSTORE per lane copies the record's 3 words from the scratch table into the slot
    # (it writes 8: the last 5 land in the next slots, which later lanes overwrite, in
    # order; the tail after the last lane is workspace). Two VSTOREs fit one bundle.
    ports, out = {}, OUT_BASE
    for g in range(groups):
        ports[g] = {"x": [out + l for l in range(8)],
                    "c1": [("m", mem_out + 24 * g + 3 * l + left) for l in range(8)],
                    "c2": [("m", mem_out + 24 * g + 3 * l + right) for l in range(8)]}
        out += 8
    address_word = {}

    def slot_address(g, lane):
        addr = mem_out + 24 * g + 3 * lane
        if addr not in address_word:
            address_word[addr] = OUT_BASE + 200 + len(address_word)
            consts.words[address_word[addr]] = addr
        return address_word[addr]

    stages = [[pc] for pc in range(n_pro)]
    tables = {n_pro - 1: [family_pc[pairs[0]] + c for c in range(64)]}
    for idx, (g, j) in enumerate(pairs):
        pc0, p, v = family_pc[(g, j)], ports[g], group_inputs(g)["v"]
        la, lb = 2 * j, 2 * j + 1
        nxt = pairs[idx + 1] if idx + 1 < len(pairs) else None
        jump = ("jump", exit_pc) if nxt is None else ("jump_indirect", tvec[nxt[0]] + 2 * nxt[1])
        for ka in range(8):
            for kb in range(8):
                code[pc0 + 8 * ka + kb] = {
                    "alu": [("^", p["x"][la], v + la, record_word(table, ka, root)),
                            ("^", p["x"][lb], v + lb, record_word(table, kb, root))],
                    # Slot order matters: lane b's VSTORE overlaps lane a's tail and wins.
                    "store": [("vstore", slot_address(g, la), record_word(table, ka, 0)),
                              ("vstore", slot_address(g, lb), record_word(table, kb, 0))],
                    "flow": [jump]}
        cases = [pc0 + c for c in range(64)]
        stages.append(cases)
        if nxt is not None:
            for c in cases:
                tables[c] = [family_pc[nxt] + n for n in range(64)]
    program_workspace = frozenset(range(mem_out, mem_out + 24 * groups + VLEN - 3))
    code.append({})
    stages.append([exit_pc])
    return Program("native-chain", code, ports, consts.words, stages, tables,
                   "native dispatch the 861's way: table once, vector targets, one chain, one-bundle cases "
                   "(2 XOR, 2 record VSTOREs, 1 jump)", workspace=program_workspace, record_fields=record_fields)


def _remap(bundle, remap):
    out = {}
    for engine, slots in bundle.items():
        new = []
        for slot in slots:
            op, *args = slot
            if engine == "flow" and op in ("jump",):
                new.append(tuple(slot))
                continue
            if engine == "load" and op == "const":
                new.append((op, remap.get(args[0], args[0]), args[1]))
                continue
            if engine == "flow" and op == "add_imm":
                new.append((op, remap.get(args[0], args[0]), remap.get(args[1], args[1]), args[2]))
                continue
            new.append((op, *(remap.get(a, a) for a in args)))
        out[engine] = new
    return out


def build_select_vselect(groups):
    consts = Consts()
    table = TMP_BASE
    ops = table_load(consts, table)
    bvec = TMP_BASE + 24  # 24 broadcast vectors: record k field f at bvec + 8 (3k + f)
    for k in range(8):
        for f in range(3):
            ops.append(("valu", ("vbroadcast", bvec + 8 * (3 * k + f), record_word(table, k, f))))
    ports = {}
    out = OUT_BASE
    for g in range(groups):
        inp = group_inputs(g)
        fields = []
        for f in range(3):
            # Two alternating sets of 7 temporaries (TMP + 216.., + 272..), shared by all groups.
            tmp = TMP_BASE + 216 + 56 * (f % 2)
            level = [bvec + 8 * (3 * k + f) for k in range(8)]
            for bit in ("b2", "b1", "b0"):  # b2 picks within pairs of records, b0 last
                nxt = []
                for m in range(len(level) // 2):
                    if len(level) == 2 and f:
                        dest = out + 8 * f  # child fields land in their ports
                    else:
                        dest, tmp = tmp, tmp + 8
                    ops.append(("flow", ("vselect", dest, inp[bit], level[2 * m + 1], level[2 * m])))
                    nxt.append(dest)
                level = nxt
            fields.append(level[0])
        ops.append(("valu", ("^", out, inp["v"], fields[0])))
        ports[g] = {"x": [out + l for l in range(8)], "c1": [out + 8 + l for l in range(8)],
                    "c2": [out + 16 + l for l in range(8)]}
        out += 24
    code = list_schedule(ops)
    return Program("select-vselect", code, ports, consts.words, [[pc] for pc in range(len(code))], {},
                   "vselect trees over broadcast records (bits-flow)")


def build_select_mobius(groups):
    consts = Consts()
    table = TMP_BASE
    ops = table_load(consts, table)
    coef = TMP_BASE + 24  # level-2 differences: field f coefficient c at coef + 8 f + c
    work = TMP_BASE + 48  # level-0 and level-1 differences
    source = {}  # (f, c) -> word holding coefficient c of field f
    for f in range(3):
        r = [record_word(table, k, f) for k in range(8)]
        # Mobius transform over bits (b2 = bit 0 of k, b1 = bit 1, b0 = bit 2).
        cur = r
        for level, bit in enumerate((1, 2, 4)):
            nxt = list(cur)
            for k in range(8):
                if k & bit:
                    dest = coef + 8 * f + k if level == 2 else work + 16 * f + 8 * level + k
                    ops.append(("alu", ("-", dest, cur[k], cur[k ^ bit])))
                    nxt[k] = dest
            cur = nxt
        for k in range(8):
            source[(f, k)] = cur[k]  # c0 is r0 itself; others are the last difference
    cvec = TMP_BASE + 96
    for f in range(3):
        for c in range(8):
            ops.append(("valu", ("vbroadcast", cvec + 8 * (8 * f + c), source[(f, c)])))
    ports = {}
    out = OUT_BASE
    for g in range(groups):
        inp = group_inputs(g)
        res = []
        for f in range(3):
            c = [cvec + 8 * (8 * f + i) for i in range(8)]
            # f(k) = c0 + b2 c1 + b1 (c2 + b2 c3) + b0 (c4 + b2 c5 + b1 (c6 + b2 c7))
            # One set of six temporaries (TMP + 288..335) and the node (TMP + 336) for all.
            u1, u2, u3, u4, u5, u6 = (TMP_BASE + 288 + 8 * i for i in range(6))
            dest = out + 8 * f if f else TMP_BASE + 336
            ops += [("valu", ("multiply_add", u1, inp["b2"], c[7], c[6])),
                    ("valu", ("multiply_add", u2, inp["b2"], c[5], c[4])),
                    ("valu", ("multiply_add", u3, inp["b2"], c[3], c[2])),
                    ("valu", ("multiply_add", u4, inp["b2"], c[1], c[0])),
                    ("valu", ("multiply_add", u5, inp["b1"], u1, u2)),
                    ("valu", ("multiply_add", u6, inp["b1"], u3, u4)),
                    ("valu", ("multiply_add", dest, inp["b0"], u5, u6))]
            res.append(dest)
        ops.append(("valu", ("^", out, inp["v"], res[0])))
        ports[g] = {"x": [out + l for l in range(8)], "c1": [out + 8 + l for l in range(8)],
                    "c2": [out + 16 + l for l in range(8)]}
        out += 24
    code = list_schedule(ops)
    return Program("select-mobius", code, ports, consts.words, [[pc] for pc in range(len(code))], {},
                   "multiply-adds over Mobius coefficients (mobius)")


def build_native_gather(groups, *, record_fields=(0, 1, 2)):
    root, left, right = record_fields
    if sorted(record_fields) != [0, 1, 2]:
        raise ValueError("expected the three record field offsets")
    consts = Consts()
    neg3 = consts.vector([-3] * 8)
    ops: list[tuple[str, tuple]] = []
    ports = {}
    tmp = TMP_BASE
    # Offset vectors P - d are resident in the 895 (shared by all 32 groups); here they are
    # built once from P (charged: 1 broadcast and 3 VALU subtractions).
    pvec = tmp
    ops.append(("valu", ("vbroadcast", pvec, P_WORD)))
    off = {}
    for d in (6, 12, 18):
        off[d] = tmp + d // 6 * 8
        ops.append(("valu", ("-", off[d], pvec, consts.vector([d] * 8))))
    off[0] = pvec
    for g in range(groups):
        inp = group_inputs(g)
        hi, lo, top, addr = TMP_BASE + 32, TMP_BASE + 40, TMP_BASE + 48, TMP_BASE + 56  # shared
        pkt = OUT_BASE + 64 * g  # packets stay live: their lanes 1, 2 are the child ports
        ops += [("flow", ("vselect", hi, inp["b1"], off[18], off[12])),
                ("flow", ("vselect", lo, inp["b1"], off[6], off[0])),
                ("flow", ("vselect", top, inp["b0"], hi, lo)),
                ("valu", ("multiply_add", addr, inp["b2"], neg3, top))]
        for l in range(8):
            ops.append(("load", ("vload", pkt + 8 * l, addr + l)))
        x = OUT_BASE + 256 + 8 * g
        for l in range(8):
            ops.append(("alu", ("^", x + l, inp["v"] + l, pkt + 8 * l + root)))
        ports[g] = {"x": [x + l for l in range(8)], "c1": [pkt + 8 * l + left for l in range(8)],
                    "c2": [pkt + 8 * l + right for l in range(8)]}
    code = list_schedule(ops)
    return Program("native-gather", code, ports, consts.words, [[pc] for pc in range(len(code))], {},
                   "895 site: 3 vselects + FMA address, 8 VLOADs, 8 scalar XORs", record_fields=record_fields)


BUILDERS = {
    "native-chain": build_native_chain,
    "861-dispatch": build_861_dispatch,
    "861-dispatch-store": build_861_dispatch_store,
    "native-dispatch": build_native_dispatch,
    "select-vselect": build_select_vselect,
    "select-mobius": build_select_mobius,
    "native-gather": build_native_gather,
}


# =============================================================================
# Background load
# =============================================================================


def background_ops(n_alu: int, n_valu: int, n_load: int = 0, n_flow: int = 0):
    """Background work, round-robin over its words: consecutive ops touch distinct words.

    ALU and VALU ops increment words in place, LOAD ops write constants (op i writes i + 1
    to word i % 2), FLOW ops are an add_imm chain on one word: every op is observable.
    """
    return {
        "alu": [("+", BG_ALU + i % N_BG_ALU, BG_ALU + i % N_BG_ALU, ONE) for i in range(n_alu)],
        "valu": [("+", BG_VALU + 8 * (i % N_BG_VALU), BG_VALU + 8 * (i % N_BG_VALU), ONE_VEC)
                 for i in range(n_valu)],
        "load": [("const", BG_LOAD + i % N_BG_LOAD, i + 1) for i in range(n_load)],
        "flow": [("add_imm", BG_FLOW, BG_FLOW, 1) for _ in range(n_flow)],
    }


def add_background(program: Program, n_alu: int, n_valu: int, n_load: int = 0, n_flow: int = 0):
    """Place the background ops in free slots along the executed path, in order, then append.

    A stage takes at most one op per background word (the round-robin order and the
    engine capacities, 12 = N_BG_ALU and 6 = N_BG_VALU, guarantee it), so ops on one word
    land in strictly later stages and their chain is respected. In a case family every
    case gets the same ops: the same dynamic work on every path.
    """
    code = [{e: list(s) for e, s in b.items()} for b in program.code]
    pending = background_ops(n_alu, n_valu, n_load, n_flow)
    dispatch = bool(program.stages) and not program.code[program.stages[-1][0]]
    for stage in program.stages[:-1] if dispatch else program.stages:
        for engine, ops in pending.items():
            free = min(CAPS[engine] - len(code[pc].get(engine, ())) for pc in stage)
            take, ops[:] = ops[:free], ops[free:]
            if take:
                for pc in stage:
                    code[pc].setdefault(engine, []).extend(take)
    extra = []
    while any(pending.values()):
        b = {}
        for engine, ops in pending.items():
            if ops:
                b[engine], ops[:] = ops[:CAPS[engine]], ops[CAPS[engine]:]
        extra.append(b)
    if dispatch:
        # Dispatch programs end in an empty exit bundle: the extra work goes there and after.
        code = code[:program.stages[-1][0]] + (extra or [{}])
    else:
        code += extra
    return code


# =============================================================================
# Spec and verification
# =============================================================================


def spec(terms: Terms, program: Program, groups: int, n_alu: int, n_valu: int, n_load: int = 0,
         n_flow: int = 0, p_value: int | None = None) -> Spec:
    inp = lambda a: terms._intern(("in", a))  # noqa: E731
    P = inp(P_WORD) if p_value is None else terms.const(p_value)
    scratch, memory = {}, {}
    for g in range(groups):
        w = group_inputs(g)
        for l in range(8):
            b0, b1, b2 = (inp(w[b] + l) for b in ("b0", "b1", "b2"))
            k = terms.binop("+", terms.binop("*", terms.const(4), b0),
                            terms.binop("+", terms.binop("*", terms.const(2), b1), b2))
            base = terms.binop("-", P, terms.binop("*", terms.const(3), k))
            field_ = [terms.mem(terms.binop("+", base, terms.const(f)) if f else base) for f in range(3)]
            port = program.ports[g]
            root, left, right = program.record_fields
            scratch[port["x"][l]] = terms.binop("^", inp(w["v"] + l), field_[root])
            for name_, f in (("c1", left), ("c2", right)):
                where = port[name_][l]
                if isinstance(where, tuple):  # a memory port
                    memory[terms.const(where[1])] = field_[f]
                else:
                    scratch[where] = field_[f]
    one = terms.const(1)
    for words, n, width in ((BG_ALU, n_alu, N_BG_ALU), (BG_VALU, n_valu, N_BG_VALU)):
        lanes = 1 if words == BG_ALU else 8
        for w in range(width):
            for lane in range(lanes):
                word = words + w * lanes + lane
                value = inp(word)
                for _ in range(n // width + (w < n % width)):
                    value = terms.binop("+", value, one)
                scratch[word] = value
    for w in range(N_BG_LOAD):
        writes = [i + 1 for i in range(n_load) if i % N_BG_LOAD == w]
        if writes:
            scratch[BG_LOAD + w] = terms.const(writes[-1])
    if n_flow:
        scratch[BG_FLOW] = inp(BG_FLOW)
        for _ in range(n_flow):
            scratch[BG_FLOW] = terms.binop("+", scratch[BG_FLOW], one)
    return Spec(scratch, memory, unobserved=program.workspace)


def live_ins(groups):
    words = [P_WORD, BG_FLOW, *range(BG_ALU, BG_ALU + N_BG_ALU), *range(BG_VALU, BG_VALU + 8 * N_BG_VALU)]
    for g in range(groups):
        w = group_inputs(g)
        words += [w[n] + l for n in ("b0", "b1", "b2", "v") for l in range(8)]
    return words


# Memory layouts (solver/memory_contract/benchmark.py): records at inp_indices_p + 224..247 (the
# 895's packet table, P = inp_indices_p + 245), child slots from inp_indices_p (the indices
# region: may-overwrite under the frame-preserving contract, unobserved under values-only).
LAYOUT_HEADERS = {
    "frozen7": [16, 2047, 256, 10, 7, 2054, 2310],
    "local8": [16, 2047, 256, 10, 8, 2055, 2311, 2567],
}
SHAPE = {"forest_height": 10, "batch_size": 256, "rounds": 16}


def stored_words(code, consts) -> set[int]:
    """Every memory word any store in `code` can write (store addresses are resident constants)."""
    words = set()
    for bundle in code:
        for slot in bundle.get("store", ()):
            if slot[1] not in consts:
                raise ValueError(f"store address s[{slot[1]}] is not a resident constant: {slot}")
            base = consts[slot[1]]
            words.update(range(base, base + (VLEN if slot[0] == "vstore" else 1)))
    return words


def contract_check(code, consts, layout: str) -> dict:
    """Check every store destination against the benchmark memory regions."""
    from solver.memory_contract import MemoryContract
    from solver.memory_contract.benchmark import BENCHMARK

    entry = BENCHMARK.entry(layout, 123, SHAPE)
    ranges = BENCHMARK.ranges(layout, entry)
    regions = set()
    for word in stored_words(code, consts):
        region = next((name for name, span in ranges.items() if word in span), None)
        if region is None:
            raise ValueError(f"store outside the benchmark memory regions: {word}")
        regions.add(region)
    allowed = {}
    for name in ("frame-preserving", "graded"):
        contract = MemoryContract.preset(name)
        allowed[name] = all(contract.may_write(region) for region in regions)
    return {
        "layout": layout,
        "regions_written": sorted(regions),
        "source": "solver.memory_contract",
        "allowed": allowed,
    }


def run(name: str, groups: int, n_alu: int = 0, n_valu: int = 0, n_load: int = 0, n_flow: int = 0,
        layout: str | None = None) -> dict:
    """Build, prove and measure one program. With `layout`, P and the child slots are the real
    addresses of that layout (records in the indices region), the header is known memory, and
    the stores are checked against the memory contracts."""
    import inspect

    p_value = mem_out = None
    kwargs = {}
    if layout is not None:
        idx_p = LAYOUT_HEADERS[layout][5]
        p_value, mem_out = idx_p + 245, idx_p
        if "mem_out" in inspect.signature(BUILDERS[name]).parameters:
            kwargs["mem_out"] = mem_out
    program = BUILDERS[name](groups, **kwargs)
    consts = dict(program.constants)
    if p_value is not None:
        consts[P_WORD] = p_value
    assert max(w for w in consts if not OUT_BASE <= w < TMP_BASE) < ONE, f"{name}: constants overflow their region"
    code = program.code
    if n_alu or n_valu or n_load or n_flow:
        consts[ONE] = 1
        consts.update({ONE_VEC + l: 1 for l in range(8)})
        code = add_background(program, n_alu, n_valu, n_load, n_flow)
    terms = Terms()
    bits = {group_inputs(g)[b] + l: (0, 1) for g in range(groups) for b in ("b0", "b1", "b2") for l in range(8)}
    report = verify(code, spec(terms, program, groups, n_alu, n_valu, n_load, n_flow, p_value),
                    live_ins=live_ins(groups), scratch_constants=consts, domains=bits, terms=terms,
                    tables=program.tables or None, order="time",
                    header=LAYOUT_HEADERS[layout] if layout else ())
    issues = [dict(zip(ENGINES, v)) for v in report.path_issues]
    return {
        "program": name, "groups": groups,
        "background": {"alu": n_alu, "valu": n_valu, "load": n_load, "flow": n_flow},
        "status": report.status, "findings": [f.message for f in report.findings[:3]],
        "cycles_worst": report.cycles_max, "cycles_best": report.cycles_min,
        "issues_per_path": issues,
        "code_bundles": len(code), "resident_constants": len(consts) - 1,
        "indirect_sites": len(report.forks), "assumptions": report.assumptions[1:],
        "cycles_exact": report.cycles_exact, "layout": layout,
        "contract": contract_check(code, consts, layout) if layout else None,
        "how": program.how,
    }


LADDER_VARIANTS = (
    ("g1", 1, (0, 0, 0, 0), "one group, unloaded (latency)"),
    ("g4-895mix", 4, (480, 240, 80, 40), "four groups (the 861's 16-stage cohort) under 40 cycles of background at the 895's average issue rates"),
    ("g4-loadbound", 4, (480, 240, 80, 20), "four groups, background with FLOW at half: LOAD binds"),
    ("g4-flowbound", 4, (480, 240, 40, 40), "four groups, background with LOAD at half: FLOW binds"),
)


def register_ladder(api) -> list:
    """Register the dispatch rungs with the reduced ladder (scripts/reduced_ladder.py, PR #232).

    `api` is that module. Reference: the 861's case encoding with children stored
    (861-dispatch-store); native: our 895 gather form and our dispatch prototype. Both
    sides are proved on every path by cfg_dataflow, so the cycle counts are executed
    lengths over all paths.
    """
    registered = []
    for native in ("native-gather", "native-dispatch"):
        for tag, groups, mix, what in LADDER_VARIANTS:
            def run_rung(ctx, native=native, groups=groups, mix=mix):
                sides = {}
                for role, name in (("native", native), ("reference", "861-dispatch-store")):
                    row = run(name, groups, *mix)
                    issues = row["issues_per_path"][0] if len(row["issues_per_path"]) == 1 else {}
                    sides[role] = api.Program(
                        cycles=row["cycles_worst"] if row["status"] == "PROVED" else None,
                        issues=issues,
                        checked=f"cfg_dataflow {row['status']} on every path, all inputs with Boolean bits",
                        note=row["how"])
                return api.Outcome(native=sides["native"], reference=sides["reference"],
                                   note="worst-case path cycles; background placed in free slots, then appended")
            registered.append(api.register(api.Rung(
                name=f"dispatch-route-{native.split('-')[1]}-{tag}", family="dispatch",
                interface="depth-3 record routing per lane: x = V ^ node[k], child1[k], child2[k]; "
                          "k = 4 b0 + 2 b1 + b2 from Boolean bit vectors; records in memory at P - 3k",
                machine="full 12/6/2/2/1", contract=f"{what}; outputs in scratch (861 form: children in memory)",
                native_how=BUILDERS[native](1).how, reference_how=BUILDERS["861-dispatch-store"](1).how,
                reference_kind="public-motif", run=run_rung, cost="light",
                doc="docs/research/dispatch-rungs.md")))
    return registered


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--groups", type=int, nargs="+", default=[1, 4])
    ap.add_argument("--programs", nargs="+", default=list(BUILDERS))
    ap.add_argument("--background", type=int, nargs=4, action="append", metavar=("ALU", "VALU", "LOAD", "FLOW"),
                    help="a background mix for a loaded variant (repeatable). Default: 40 cycles at the "
                         "895's average issue rates (480 240 80 40), and the same with FLOW (480 240 80 20) "
                         "or LOAD (480 240 40 40) at half, so that LOAD or FLOW binds")
    ap.add_argument("--layout", choices=LAYOUT_HEADERS, help="use concrete header and memory addresses")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    mixes = [tuple(m) for m in (args.background or [(480, 240, 80, 40), (480, 240, 80, 20), (480, 240, 40, 40)])]
    rows = []
    for g in args.groups:
        for load in [(0, 0, 0, 0)] + mixes:
            for name in args.programs:
                row = run(name, g, *load, layout=args.layout)
                rows.append(row)
                i = row["issues_per_path"][0] if row["issues_per_path"] else {}
                print(f"G={g} bg={load} {name:16s} {row['status']:8s} worst {row['cycles_worst']} "
                      f"best {row['cycles_best']}  per path " + " ".join(f"{e}={i.get(e)}" for e in ENGINES)
                      + f"  paths-vectors={len(row['issues_per_path'])} bundles={row['code_bundles']}", flush=True)
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1) + "\n")
    return 0 if all(r["status"] == "PROVED" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
