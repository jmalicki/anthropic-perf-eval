"""Partition every executed arithmetic lane of a frozen-machine kernel by semantic role.

The kernel (any instruction JSON, straight-line or with indirect jumps) runs on the
vendored frozen simulator while a shadow machine records, for every scratch and
memory word, the dynamic instruction lane that last wrote it. That gives a dynamic
dependence graph whose nodes are executed lanes (one per ALU slot, eight per VALU
slot, one per loaded, selected or stored word) and whose edges are labelled data,
address (load/store address operand), condition (select condition) or jump.

Each arithmetic lane (ALU slot, or one of the eight lanes of a VALU slot) gets
exactly one role:

1. Anchors, matched by operand values against the reference walk
   (``scripts.public_hash_trace.signatures``): ``hash`` (the ten-operation core,
   per round), ``hash C5 repair``, ``node xor`` and ``parity`` (branch bit and
   early producers). A later lane that repeats an already matched
   (signature, round, lane) is ``duplicate anchor``.
2. ``dead``: the lane's value reaches no anchor, no select condition, no load or
   store address, no jump and no final memory word.
3. ``broadcast``: any other ``vbroadcast`` lane.
4. By what the value depends on (taint through every edge, from the initial
   memory regions): no input value and no tree word -> ``constant/setup``;
   tree words but no input value -> ``tree preprocessing``.
5. Input-dependent lanes by what they reach (forward, stopping at anchors):
   a jump -> ``dispatch key``; a load or store address -> ``index/address``;
   an anchor or a select condition -> ``select/route``; a final output word ->
   ``output``; a final header/tree/index word -> ``frame``; else ``other``.

The round of an anchor is the reference round it matches; the round of any other
lane is the earliest anchor round its value reaches (None if it reaches none).

Run on two seeds; the role table must not depend on the seed, else the tool
reports which roles moved. This is a census of executed work on sampled inputs,
not a proof of what every input executes, and not a lower bound.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random
import sys

from scripts.public_hash_trace import signatures, key as sig_key
from upstream.tests import frozen_problem as fp

VLEN = fp.VLEN
ISSUE_ENGINES = ("alu", "valu", "load", "store", "flow")

# Edge kinds.
DATA, ADDR, COND, JUMP = 0, 1, 2, 3
# Reach bits.
R_HASH, R_NODE, R_PARITY, R_LOADADDR, R_STOREADDR, R_COND, R_JUMP, R_OUTPUT, R_FRAME = (1 << i for i in range(9))
R_ANCHOR = R_HASH | R_NODE | R_PARITY
ANCHOR_BIT = {"hash": R_HASH, "hash C5 repair": R_HASH, "node xor": R_NODE, "parity": R_PARITY}
REACH_NAMES = ((R_HASH, "hash"), (R_NODE, "node"), (R_PARITY, "parity"), (R_LOADADDR, "load-addr"),
               (R_STOREADDR, "store-addr"), (R_COND, "cond"), (R_JUMP, "jump"), (R_OUTPUT, "output"),
               (R_FRAME, "frame"))
# Taint bits.
T_VALUE, T_TREE, T_HEADER, T_INDEX, T_OTHER = (1 << i for i in range(5))

ROLE_ORDER = [
    "hash", "hash C5 repair", "node xor", "parity", "duplicate anchor",
    "select/route", "index/address", "dispatch key", "tree preprocessing",
    "broadcast", "constant/setup", "output", "frame", "other", "dead",
]


def anchor_category(label: str) -> str:
    if label.startswith("node "):
        return "node xor"
    if label.startswith(("branch ", "early ")):
        return "parity"
    if label in ("tail C5 into e", "tail C5 into shift", "tail restore lazy"):
        return "hash C5 repair"
    return "hash"


class Graph:
    __slots__ = ("preds", "kind", "info", "taint")

    def __init__(self):
        self.preds: list[tuple] = []
        self.kind: list[str] = []
        self.info: list = []
        self.taint: list[int] = []

    def add(self, kind, preds, info=None, taint=None):
        if taint is None:
            taint = 0
            for p, _ in preds:
                taint |= self.taint[p]
        self.preds.append(tuple(preds))
        self.kind.append(kind)
        self.info.append(info)
        self.taint.append(taint)
        return len(self.kind) - 1


class TraceMachine(fp.Machine):
    """Frozen machine plus a shadow provenance machine."""

    def __init__(self, mem, program, layout, expected):
        super().__init__(mem, program, fp.DebugInfo(scratch_map={}), n_cores=1)
        self.enable_pause = self.enable_debug = False
        self.g = Graph()
        self.layout = layout
        self.expected = expected
        self.scratch_init = self.g.add("init", (), "scratch", 0)
        self.sp = [self.scratch_init] * fp.SCRATCH_SIZE
        self.mp: dict[int, int] = {}
        self.arith: list[int] = []  # node ids of arithmetic lanes
        self.sigs: dict[int, tuple] = {}  # node -> matched (label, round, lane) list
        self.jumps: list[int] = []
        # Count the bundles actually visited, including control transfers.
        self.issued = dict.fromkeys(ISSUE_ENGINES, 0)
        self.label_overlaps: Counter = Counter()  # lanes whose operands match anchors of two roles

    def mem_node(self, addr):
        node = self.mp.get(addr)
        if node is None:
            region = self.layout(addr)
            taint = {"values": T_VALUE, "tree": T_TREE, "header": T_HEADER, "indices": T_INDEX}.get(region, T_OTHER)
            node = self.g.add("init", (), ("mem", addr, region), taint)
            self.mp[addr] = node
        return node

    def arith_node(self, pc, engine, si, lane, op, preds, values):
        n = self.g.add(engine, preds, (pc, engine, si, lane, op, (self.cycle, si)))
        self.arith.append(n)
        matches = self.expected.get(sig_key(op, *values), ())
        if matches:
            self.sigs[n] = matches
        return n

    def step(self, instr, core):
        pc = core.pc - 1
        for engine in self.issued:
            self.issued[engine] += len(instr.get(engine, ()))
        sp, g = self.sp, self.g
        sc = core.scratch
        pw: dict[int, int] = {}
        mw: dict[int, int] = {}
        for name, slots in instr.items():
            if name == "debug":
                continue
            for si, slot in enumerate(slots):
                op = slot[0]
                if name == "alu":
                    _, d, a, b = slot
                    pw[d] = self.arith_node(pc, "alu", si, 0, op, ((sp[a], DATA), (sp[b], DATA)), (sc[a], sc[b]))
                elif name == "valu":
                    if op == "vbroadcast":
                        _, d, s = slot
                        for i in range(VLEN):
                            pw[d + i] = self.arith_node(pc, "valu", si, i, op, ((sp[s], DATA),), (sc[s],))
                    elif op == "multiply_add":
                        _, d, a, b, c = slot
                        for i in range(VLEN):
                            pw[d + i] = self.arith_node(
                                pc, "valu", si, i, op,
                                ((sp[a + i], DATA), (sp[b + i], DATA), (sp[c + i], DATA)),
                                (sc[a + i], sc[b + i], sc[c + i]))
                    else:
                        _, d, a, b = slot
                        for i in range(VLEN):
                            pw[d + i] = self.arith_node(
                                pc, "valu", si, i, op, ((sp[a + i], DATA), (sp[b + i], DATA)),
                                (sc[a + i], sc[b + i]))
                elif name == "load":
                    if op == "const":
                        pw[slot[1]] = g.add("const", (), None, 0)
                    elif op == "load":
                        _, d, a = slot
                        pw[d] = g.add("load", ((sp[a], ADDR), (self.mem_node(sc[a]), DATA)),
                                      (pc, "load", si, 0, op, (self.cycle, si)))
                    elif op == "load_offset":
                        _, d, a, off = slot
                        pw[d + off] = g.add("load", ((sp[a + off], ADDR), (self.mem_node(sc[a + off]), DATA)),
                                            (pc, "load", si, off, op, (self.cycle, si)))
                    elif op == "vload":
                        _, d, a = slot
                        base = sc[a]
                        for i in range(VLEN):
                            pw[d + i] = g.add("load", ((sp[a], ADDR), (self.mem_node(base + i), DATA)),
                                              (pc, "load", si, i, op, (self.cycle, si)))
                    else:
                        raise NotImplementedError(slot)
                elif name == "store":
                    _, a, s = slot
                    base = sc[a]
                    for i in range(VLEN if op == "vstore" else 1):
                        mw[base + i] = g.add("store", ((sp[a], ADDR), (sp[s + i], DATA)),
                                         ("mem", base + i, pc, si, i, op, (self.cycle, si)))
                elif name == "flow":
                    if op == "select":
                        _, d, c, a, b = slot
                        pw[d] = g.add("flow", ((sp[c], COND), (sp[a], DATA), (sp[b], DATA)), (pc, "flow", si, 0, op, (self.cycle, si)))
                    elif op == "vselect":
                        _, d, c, a, b = slot
                        for i in range(VLEN):
                            pw[d + i] = g.add("flow", ((sp[c + i], COND), (sp[a + i], DATA), (sp[b + i], DATA)),
                                              (pc, "flow", si, i, op, (self.cycle, si)))
                    elif op == "add_imm":
                        _, d, a, _imm = slot
                        pw[d] = g.add("flow", ((sp[a], DATA),), (pc, "flow", si, 0, op, (self.cycle, si)))
                    elif op in ("jump_indirect", "cond_jump", "cond_jump_rel"):
                        self.jumps.append(g.add("jump", ((sp[slot[1]], JUMP),)))
                    elif op == "coreid":
                        pw[slot[1]] = g.add("const", (), None, 0)
                    elif op in ("jump", "halt", "pause", "trace_write"):
                        pass
                    else:
                        raise NotImplementedError(slot)
                else:
                    raise NotImplementedError(name)
        super().step(instr, core)
        for addr, n in pw.items():
            sp[addr] = n
        self.mp.update(mw)


def extra_signatures(tree, inputs, expected):
    """Parity forms public_hash_trace does not list: the lazy and true bit as ``x % 2``.

    Kiet1308's 865 forms the branch bit with ``%``; the value is the same as ``& 1``.
    """
    c5 = fp.HASH_STAGES[5][1]
    indices = list(inputs.indices)
    values = list(inputs.values)
    for r in range(inputs.rounds):
        for lane, (idx, val) in enumerate(zip(indices, values)):
            h = fp.myhash(val ^ tree.values[idx])
            expected[sig_key("%", h ^ c5, 2)].append(("branch lazy bit mod", r, lane))
            expected[sig_key("%", h, 2)].append(("branch true bit mod", r, lane))
            idx = 2 * idx + 1 + (h & 1)
            indices[lane] = 0 if idx >= len(tree.values) else idx
            values[lane] = h


def run(program, seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    expected, output = signatures(tree, inputs)
    extra_signatures(tree, inputs, expected)
    forest, indices, values = mem[4], mem[5], mem[6]

    def layout(addr):
        if addr < forest:
            return "header"
        if addr < indices:
            return "tree"
        if addr < values:
            return "indices"
        if addr < values + 256:
            return "values"
        return "extra"

    m = TraceMachine(mem, program, layout, expected)
    m.run()
    if m.mem[values:values + 256] != output:
        raise ValueError(f"frozen output mismatch at seed {seed}")
    return m, layout, values


def classify(m: TraceMachine, layout, values):
    g = m.g
    n_nodes = len(g.kind)
    # Anchors: first instance of each (label, round, lane) wins; later repeats are duplicates.
    anchor_role: dict[int, str] = {}
    anchor_round: dict[int, int] = {}
    anchor_label: dict[int, str] = {}
    seen: set = set()
    for n in m.arith:  # time order
        matches = m.sigs.get(n)
        if not matches:
            continue
        fresh = [(lab, r, lane) for lab, r, lane in matches if (lab, r, lane) not in seen]
        labels = sorted({lab for lab, _, _ in (fresh or matches)})
        if len({anchor_category(x) for x in labels}) > 1:
            m.label_overlaps[tuple(labels)] += 1
        lab = labels[0]
        anchor_label[n] = lab
        anchor_round[n] = min(r for l2, r, _ in (fresh or matches) if l2 == lab)
        if fresh:
            anchor_role[n] = anchor_category(lab)
            seen.update(fresh)
        else:
            anchor_role[n] = "duplicate anchor"
    # Final memory words: output values and frame (header/tree/indices written by the kernel).
    reach = [0] * n_nodes
    rnd = [99] * n_nodes
    for addr, n in m.mp.items():
        if g.kind[n] != "store":
            continue
        region = layout(addr)
        if region == "values":
            reach[n] |= R_OUTPUT
            rnd[n] = min(rnd[n], 15)
        elif region in ("header", "tree", "indices"):
            reach[n] |= R_FRAME
    for c in range(n_nodes - 1, -1, -1):
        preds = g.preds[c]
        if not preds:
            continue
        kind = g.kind[c]
        is_anchor = c in anchor_role and anchor_role[c] != "duplicate anchor"
        for p, e in preds:
            if is_anchor:
                bits, r = ANCHOR_BIT[anchor_role[c]], anchor_round[c]
            elif e == ADDR:
                bits, r = (R_LOADADDR if kind == "load" else R_STOREADDR), rnd[c]
            elif e == COND:
                bits, r = R_COND, rnd[c]
            elif e == JUMP:
                bits, r = R_JUMP, 99
            else:
                bits, r = reach[c], rnd[c]
            reach[p] |= bits
            if r < rnd[p]:
                rnd[p] = r
    roles = {}
    for n in m.arith:
        info = g.info[n]
        op = info[4]
        if n in anchor_role:
            role, r = anchor_role[n], anchor_round[n]
        else:
            bits, t, r = reach[n], g.taint[n], rnd[n]
            if bits == 0:
                role = "dead"
            elif op == "vbroadcast":
                role = "broadcast"
            elif not t & T_VALUE:
                role = "tree preprocessing" if t & T_TREE else "constant/setup"
            elif bits & R_JUMP:
                role = "dispatch key"
            elif bits & (R_LOADADDR | R_STOREADDR):
                role = "index/address"
            elif bits & (R_ANCHOR | R_COND):
                role = "select/route"
            elif bits & R_OUTPUT:
                role = "output"
            elif bits & R_FRAME:
                role = "frame"
            else:
                role = "other"
            r = None if r == 99 else r
        roles[n] = (role, r, op, info[1], g.taint[n], anchor_label.get(n) or reach_name(reach[n]))
    # Flow slots (not arithmetic lanes, reported separately): what each selected word feeds.
    slot_reach: dict[tuple, list] = {}
    for n, kind in enumerate(g.kind):
        if kind != "flow" or g.info[n] is None:
            continue
        op = g.info[n][4]
        acc = slot_reach.setdefault((m_step_key(g, n), op), [0, 99])
        acc[0] |= reach[n]
        acc[1] = min(acc[1], rnd[n])
    flow = Counter()
    for (_, op), (bits, r) in slot_reach.items():
        if bits & (R_LOADADDR | R_STOREADDR):
            use = "address"
        elif bits & R_ANCHOR:
            use = "node/hash operand"
        elif bits & R_COND:
            use = "select condition"
        elif bits & R_JUMP:
            use = "dispatch key"
        elif bits & (R_OUTPUT | R_FRAME):
            use = "output/frame"
        else:
            use = "dead"
        flow[(op, use, None if r == 99 else r)] += 1
    return roles, flow


def m_step_key(g, n):
    """Identity of the executed flow slot a lane belongs to (lanes of one slot share it)."""
    return g.info[n][5]


def reach_name(bits):
    return "+".join(name for bit, name in REACH_NAMES if bits & bit) or "-"


def taint_name(t):
    return "".join(c for bit, c in ((T_VALUE, "V"), (T_TREE, "T"), (T_HEADER, "H"), (T_INDEX, "I"), (T_OTHER, "O"))
                   if t & bit) or "-"


def tabulate(m, roles, flow):
    lanes_by_role = Counter()
    by_round = defaultdict(Counter)
    by_engine = defaultdict(Counter)
    by_op = defaultdict(Counter)
    by_taint = defaultdict(Counter)
    fine = Counter()
    consumers = defaultdict(Counter)
    for n, (role, r, op, engine, t, lab) in roles.items():
        fine[(role, r, op, engine)] += 1
        if role not in ANCHOR_BIT:
            consumers[role][lab] += 1
        lanes_by_role[role] += 1
        by_round[role][r] += 1
        by_engine[role][engine] += 1
        by_op[role][op] += 1
        by_taint[role][taint_name(t)] += 1
    # The partition must cover every executed lane exactly once: check it against the slot
    # counts taken from the bundles, not from the graph the roles were assigned on.
    issued = m.issued["alu"] + 8 * m.issued["valu"]
    if len(roles) != issued or sum(lanes_by_role.values()) != issued:
        raise AssertionError(f"role partition covers {len(roles)} lanes, bundles issue {issued}")
    return {
        "cycles": m.cycle,
        "issued_slots": dict(m.issued),
        "arithmetic_lanes": sum(lanes_by_role.values()),
        "issued_alu_plus_8_valu": m.issued["alu"] + 8 * m.issued["valu"],
        "roles": {r: lanes_by_role[r] for r in ROLE_ORDER if lanes_by_role[r]},
        "by_round": {r: {str(k): v for k, v in sorted(by_round[r].items(), key=lambda kv: (kv[0] is None, kv[0] or 0))}
                     for r in ROLE_ORDER if lanes_by_role[r]},
        "by_engine": {r: dict(by_engine[r]) for r in ROLE_ORDER if lanes_by_role[r]},
        "by_opcode": {r: dict(by_op[r].most_common()) for r in ROLE_ORDER if lanes_by_role[r]},
        "by_taint": {r: dict(by_taint[r].most_common()) for r in ROLE_ORDER if lanes_by_role[r]},
        "flow_slots": [{"opcode": k[0], "feeds": k[1], "round": k[2], "slots": v}
                       for k, v in sorted(flow.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] is None, kv[0][2] or 0))],
        "reaches": {r: dict(consumers[r].most_common()) for r in ROLE_ORDER if consumers[r]},
        "by_role_round_opcode_engine": [
            {"role": k[0], "round": k[1], "opcode": k[2], "engine": k[3], "lanes": v}
            for k, v in sorted(fine.items(), key=lambda kv: (ROLE_ORDER.index(kv[0][0]), kv[0][1] is None,
                                                             kv[0][1] or 0, kv[0][2], kv[0][3]))],
    }


def native_cross_tab(roles, m, kernel_path, schedule_path):
    """Cross-tabulate roles against the compiler's SSA phase for a native straight-line kernel."""
    from scripts.native_lane_attribution import lane_sources
    sources = lane_sources(kernel_path, schedule_path)
    program = m.program
    table = Counter()
    detail = Counter()
    for n, (role, r, op, engine, _t, _lab) in roles.items():
        pc, eng, si, lane = m.g.info[n][:4]
        slot = program[pc][eng][si]
        src = sources.get((pc, eng, tuple(slot), lane))
        phase = src[0] if src else "unresolved"
        table[(role, phase)] += 1
        if src:
            detail[(role, phase, str(src[3]), str(src[1]), op)] += 1
    out = defaultdict(dict)
    for (role, phase), v in sorted(table.items()):
        out[role][phase] = v
    return {"by_phase": dict(out),
            "by_phase_region_round_opcode": [
                {"role": k[0], "phase": k[1], "region": k[2], "ssa_round": k[3], "opcode": k[4], "lanes": v}
                for k, v in sorted(detail.items())]}


def constant_origins(m, roles):
    """How the input-independent operand words of VALU lanes were produced.

    Counts distinct producer words (each word once) feeding any VALU lane, among words that depend
    on neither input values nor tree words, by producer: vbroadcast, other VALU, scalar ALU, a
    load of a word the kernel stored (broadcast through memory), a load of an initial memory word,
    a ``const`` load, a flow op, or the initial scratch zero.
    """
    g = m.g
    origin = Counter()
    seen = set()
    for n, (role, *_rest) in roles.items():
        if g.kind[n] != "valu":
            continue
        for p, _e in g.preds[n]:
            if p in seen or g.taint[p] & (T_VALUE | T_TREE):
                continue
            seen.add(p)
            kind = g.kind[p]
            if kind == "valu":
                kind = "vbroadcast" if g.info[p][4] == "vbroadcast" else "valu arithmetic"
            elif kind == "alu":
                kind = "scalar alu"
            elif kind == "load":
                src = g.preds[p][1][0]
                kind = "load of stored word" if g.kind[src] == "store" else "load of initial memory"
            elif kind == "init":
                kind = "initial scratch zero"
            origin[kind] += 1
    return dict(origin.most_common())


def target_headroom(issued, cycles):
    """Capacity minus executed work. Arithmetic pooling is an optimistic relaxation."""
    headroom = {e: cycles * fp.SLOT_LIMITS[e] - issued[e] for e in ISSUE_ENGINES}
    headroom["arithmetic_lanes"] = headroom["alu"] + VLEN * headroom["valu"]
    return headroom


def stored_address_inputs(machine):
    """Count load issues whose address consumes a reloaded word, directly or through one arithmetic op."""
    graph = machine.g
    counts = Counter()
    for node, kind in enumerate(graph.kind):
        if kind != "load":
            continue
        _, _, _, lane, load_op, _ = graph.info[node]
        if load_op == "vload" and lane != 0:
            continue  # All eight lanes use the same base register.
        address = graph.preds[node][0][0]
        if graph.kind[address] == "load":
            producer = "direct"
            operands = (address,)
        elif graph.kind[address] in ("alu", "valu"):
            producer = graph.info[address][4]
            operands = [pred for pred, _ in graph.preds[address] if graph.kind[pred] == "load"]
        else:
            continue
        regions = set()
        for operand in operands:
            memory_version = graph.preds[operand][1][0]
            if graph.kind[memory_version] == "store":
                regions.add(machine.layout(graph.info[memory_version][1]))
        if regions:
            counts[producer, tuple(sorted(regions)), load_op] += 1
    return [
        {"address_producer": producer, "stored_regions": list(regions), "load_opcode": load, "issues": count}
        for (producer, regions, load), count in sorted(counts.items())
    ]


def profile(path, seeds, schedule=None, target_cycles=None):
    raw = json.loads(path.read_text())
    program = [{e: [list(s) for s in ss] for e, ss in b.items()} for b in raw["instrs"]]
    results = []
    for seed in seeds:
        m, layout, values = run(program, seed)
        roles, flow = classify(m, layout, values)
        row = tabulate(m, roles, flow)
        row["stored_address_inputs"] = stored_address_inputs(m)
        if target_cycles is not None:
            row["target_cycles"] = target_cycles
            row["target_headroom"] = target_headroom(row["issued_slots"], target_cycles)
        row["constant_operand_words"] = constant_origins(m, roles)
        row["anchor_role_overlaps"] = {"|".join(k): v for k, v in m.label_overlaps.items()}
        row["seed"] = seed
        if schedule is not None and seed == seeds[0]:
            row["native_phase_cross_tab"] = native_cross_tab(roles, m, path, schedule)
        results.append(row)
    stable = all(r["roles"] == results[0]["roles"] for r in results)
    return {
        "kernel": str(path),
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "program_sha256": hashlib.sha256(json.dumps(raw["instrs"], separators=(",", ":"), ensure_ascii=True)
                                         .encode()).hexdigest(),
        "role_totals_seed_stable": stable,
        "per_seed": results,
    }


def markdown(results, names):
    """Tables comparing the first kernel (the native one) with each of the others, seed of the first run."""
    rows = [r["per_seed"][0] for r in results]
    roles = [role for role in ROLE_ORDER if any(role in r["roles"] for r in rows)]
    out = []
    head = "| Role | " + " | ".join(names) + " | " + " | ".join(f"{names[0]} − {n}" for n in names[1:]) + " |"
    out += [head, "|---|" + "---:|" * (2 * len(names) - 1)]
    for role in roles + ["total"]:
        vals = [r["arithmetic_lanes"] if role == "total" else r["roles"].get(role, 0) for r in rows]
        label = f"**{role}**" if role == "total" else role
        out.append(f"| {label} | " + " | ".join(f"{v:,}" for v in vals) + " | "
                   + " | ".join(f"{vals[0] - v:+,}" for v in vals[1:]) + " |")
    for role in roles:
        if role in ("hash", "node xor", "parity"):
            continue
        keys = sorted({k for r in rows for k in r["by_round"].get(role, {})},
                      key=lambda k: (k == "None", int(k) if k != "None" else 0))
        if not keys:
            continue
        out += ["", f"**{role}** by round (lanes; round = earliest reference round the value reaches; "
                    "None = reaches no anchor on this input)", "",
                "| Kernel | " + " | ".join(f"r{k}" for k in keys) + " | total |",
                "|---|" + "---:|" * (len(keys) + 1)]
        for name, r in zip(names, rows):
            br = r["by_round"].get(role, {})
            out.append(f"| {name} | " + " | ".join(f"{br.get(k, 0):,}" if br.get(k) else "·" for k in keys)
                       + f" | {r['roles'].get(role, 0):,} |")
    out += ["", "**Flow slots by what the selected word feeds** (value-producing flow only; jumps excluded)", "",
            "| Kernel | vselect address | vselect node/hash | add_imm | other |", "|---|---:|---:|---:|---:|"]
    for name, r in zip(names, rows):
        c = Counter()
        for f in r["flow_slots"]:
            if f["opcode"] == "vselect" and f["feeds"] in ("address", "node/hash operand"):
                c[f["feeds"]] += f["slots"]
            elif f["opcode"] == "add_imm":
                c["add_imm"] += f["slots"]
            else:
                c["other"] += f["slots"]
        out.append(f"| {name} | {c['address']} | {c['node/hash operand']} | {c['add_imm']} | {c['other']} |")
    out += ["", "**Input-independent VALU operand words by producer** (distinct words)", "",
            "| Kernel | " + " | ".join(sorted({k for r in rows for k in r["constant_operand_words"]})) + " |"]
    cols = sorted({k for r in rows for k in r["constant_operand_words"]})
    out.append("|---|" + "---:|" * len(cols))
    for name, r in zip(names, rows):
        out.append(f"| {name} | " + " | ".join(str(r["constant_operand_words"].get(c, 0)) for c in cols) + " |")
    if "target_headroom" in rows[0]:
        horizon = rows[0]["target_cycles"]
        cols = (*ISSUE_ENGINES, "arithmetic_lanes")
        out += ["", f"**Issue capacity remaining at {horizon} cycles** (negative values are deficits). "
                "FLOW includes jumps. Pooled arithmetic counts eight lanes per VALU.",
                "", "| Kernel | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic lanes |",
                "|---|---:|---:|---:|---:|---:|---:|"]
        for name, r in zip(names, rows):
            out.append(f"| {name} | " + " | ".join(f'{r["target_headroom"][c]:+,}' for c in cols) + " |")
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path, nargs="+")
    parser.add_argument("--seeds", type=int, nargs="+", default=[123, 9241])
    parser.add_argument("--target-cycles", type=int, help="show signed capacity remaining at this horizon")
    parser.add_argument("--native-schedule", type=Path,
                        help="scheduler JSON of the first kernel (a native straight-line build): adds an SSA-phase cross-tab")
    parser.add_argument("--markdown", action="store_true", help="print comparison tables instead of JSON")
    parser.add_argument("--names", nargs="+", help="column names for --markdown (default: file stems)")
    args = parser.parse_args()
    if args.target_cycles is not None and args.target_cycles < 1:
        parser.error("--target-cycles must be positive")
    out = []
    for i, path in enumerate(args.kernel):
        out.append(profile(path, args.seeds, args.native_schedule if i == 0 else None, args.target_cycles))
        print(f"{path}: {out[-1]['per_seed'][0]['arithmetic_lanes']} lanes", file=sys.stderr)
    if args.markdown:
        names = args.names or [p.name.split(".")[0] for p in args.kernel]
        print(markdown(out, names))
        for r, name in zip(out, names):
            if not r["role_totals_seed_stable"]:
                moved = {k: [s["roles"].get(k, 0) for s in r["per_seed"]]
                         for k in ROLE_ORDER if len({s["roles"].get(k, 0) for s in r["per_seed"]}) > 1}
                print(f"\n{name}: role totals differ between seeds {args.seeds}: {moved}")
    else:
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
