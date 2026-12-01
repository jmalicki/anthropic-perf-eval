"""Reduced setup fragments: constant vectors and address arms, native lowering vs public-style lowerings.

    uv run python -m scripts.research.setup_fragment                 # every fragment, every lowering
    uv run python -m scripts.research.setup_fragment --fragment addr-arms --json out.json

A fragment is a set of live-out values the 895's body consumes (lane-uniform constant
vectors), with live-ins = the frozen memory image (header, tree) and scratch zero. Every
lowering of a fragment is a list of symbolic ops; the module schedules it on the full
machine (12/6/2/2/1), emits bundles, runs them on the vendored frozen simulator and checks:

- every live-out vector holds the value the 895 itself broadcasts (recorded by replaying
  the 895 kernel, an independent source), on the sampled memory images;
- memory: nothing outside the lowering's declared staging words changes.

Native lowering ("native"): the 895's own SSA cone of the live-outs, op for op, with the
const/add_imm encodings the 895 chose (read from its scheduler JSON).

Lowerings that change the 895 ("880-staged", "pair-high-bcast"): see LOWERINGS.

Each lowering is scheduled twice:

- ``alone``: cycles until every live-out is ready (cycles-to-ready);
- ``binding``: together with a background of pool-filler ops worth ``--background`` lanes
  (each filler is 8 lanes, runs as one VALU op or as 8 scalar ALU ops in one cycle, like a
  shiftable body op), every op as early as possible. This models a window in which the
  kernel is lane-bound (the 895 has no idle lane from cycle 7 to cycle 887): a lowering that
  issues L fewer arithmetic lanes finishes about L/60 cycles sooner there.

The scheduler is a list scheduler (critical path first). Each result carries its lower
bound max(critical path, ceil(engine ops / width), ceil(lanes / 60)); when the schedule
meets it, the schedule is optimal for that op list (proved by the bound, no solver).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from upstream.tests import frozen_problem as fp  # noqa: E402

CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
VLEN = 8
DEFAULT_SSA = ROOT / "artifacts" / "nwb" / "895.ssa.json"
DEFAULT_KERNEL = ROOT / "artifacts" / "nwb" / "895.kernel.json"
SEEDS = (123, 9241)

# Address-arm broadcasts of the 895 (vselect arms and FMA multipliers of address steps).
ADDR_ARMS = (
    24,
    1315,
    1836,
    1839,
    1841,
    1844,
    1847,
    3739,
    3744,
    3747,
    3749,
    7230,
    7234,
    7238,
    7242,
    7243,
    7253,
)
# Cached-level leaf pairs (depth 1 and 2): (base bcast, delta bcast, high = base + delta).
PAIRS = ((63, 64, 65), (71, 72, 73), (75, 76, 77))


@dataclass
class Op:
    name: str
    engine: str
    opcode: str
    dst: str | None = None
    width: int = 1  # words written
    srcs: tuple = ()
    imm: int | None = None
    mem_write: tuple = ()  # memory words written (staging)
    mem_read: tuple = ()  # memory words read that this fragment writes
    filler: bool = False
    after: tuple = ()  # extra (op name, latency) ordering edges (WAR on staging)

    @property
    def lanes(self):
        if self.engine == "alu":
            return 1
        if self.engine == "valu":
            return VLEN
        return 0


@dataclass
class Lowering:
    name: str
    ops: list[Op]
    live_outs: dict[
        str, int
    ]  # vector vreg -> SSA id of the 895 op whose value it must hold
    staging: tuple = ()  # memory words the lowering may write
    note: str = ""


# ============================================================================
# Native cone from the 895 scheduler JSON
# ============================================================================


def load_ssa(path=DEFAULT_SSA):
    d = json.loads(Path(path).read_text())
    ops = {o["id"]: o for o in d["ssa_ops"]}
    by_dest = {}
    for o in d["ssa_ops"]:
        if o.get("dest"):
            by_dest[int(o["dest"][1:].split("_")[0])] = o
    enc = {
        o["from_const_choice"]: o["opcode"]
        for o in d["ops"]
        if "from_const_choice" in o
    }
    # ALU-derived ConstChoices (`AluDerive`): the alternative whose producers' words (a lane of
    # a vector with known lanes, e.g. the header vload under a declared header shape) are the
    # lowered op's operand addresses -> ("alu", opcode, [(producer op id, lane), ...]).
    addr = {}
    for key, a in d.get("vreg_to_addr", {}).items():
        vid = int(key.split("id: ")[1].split(",")[0])
        addr[vid] = a
    lowered = {o["from_const_choice"]: o for o in d["ops"] if "from_const_choice" in o}
    names = {"add": "+", "sub": "-", "mul": "*", "shl": "<<"}
    for o in d["ssa_ops"]:
        lo = lowered.get(o["id"])
        if (
            o["opcode"] != "const_choice"
            or lo is None
            or lo["opcode"] in ("const", "add_imm")
        ):
            continue
        reads = [int(x) for x in lo["slot"][2:4]]
        chosen = None
        for alt in o.get("const_encodings") or ():
            if alt.get("enc") != "alu" or names.get(alt["opcode"]) != lo["opcode"]:
                continue
            words = []
            for pid, value in zip(alt["producers"], alt["reads"]):
                p = ops[pid]
                lanes_known = p.get("lane_constants")
                lane = (
                    lanes_known.index(value)
                    if lanes_known and value in lanes_known
                    else 0
                )
                words.append((pid, lane, addr[int(p["dest"][1:].split("_")[0])] + lane))
            if [w[2] for w in words] == reads:
                chosen = ("alu", lo["opcode"], [(w[0], w[1]) for w in words])
                break
        if chosen is None:
            # The alu-first greedy may also add any two live constants (not an emitter
            # alternative): resolve each operand word to a constant producer at that word whose
            # values give the constant.
            target = o["srcs"][0]["Imm"] % 2**32
            at_word = defaultdict(list)
            for q in d["ssa_ops"]:
                if q.get("dest") is None:
                    continue
                base = addr.get(int(q["dest"][1:].split("_")[0]))
                if base is None:
                    continue
                if q.get("produces_constant") is not None and q["dest"].endswith("_s"):
                    at_word[base].append((q["id"], 0, q["produces_constant"] % 2**32))
                elif q["opcode"] == "const_choice":
                    at_word[base].append((q["id"], 0, q["srcs"][0]["Imm"] % 2**32))
                for k, v in enumerate(q.get("lane_constants") or ()):
                    if v is not None:
                        at_word[base + k].append((q["id"], k, v))
            fold = {
                "+": lambda x, y: (x + y) % 2**32,
                "-": lambda x, y: (x - y) % 2**32,
                "*": lambda x, y: (x * y) % 2**32,
                "<<": lambda x, y: (x << y) % 2**32,
            }[lo["opcode"]]
            for left in at_word[reads[0]]:
                for right in at_word[reads[1]]:
                    if fold(left[2], right[2]) == target:
                        chosen = (
                            "alu",
                            lo["opcode"],
                            [(left[0], left[1]), (right[0], right[1])],
                        )
                        break
                if chosen:
                    break
        if chosen is None:
            raise ValueError(
                f"ConstChoice {o['id']}: no producer pair matches the lowered slot {lo['slot']}"
            )
        enc[o["id"]] = chosen
    # lane vreg -> (vector vreg, lane): scalars that are lanes of a loaded or assembled vector
    lanes = {}
    for vec, ls in d["vector_group_lanes"].items():
        for i, lane in enumerate(ls):
            lanes[lane] = (int(vec), i)
    for lane, (vec, _i) in lanes.items():
        if lane not in by_dest and vec in by_dest:
            by_dest[lane] = by_dest[vec]
    return ops, by_dest, enc, lanes


def vname(vid):
    return f"v{vid}"


def lane_name(vid, lanes):
    """A scalar that is lane i of vector V is addressed as 'vV+i'."""
    if vid == 0:  # VReg 0 is scratch address 0, always zero (s0)
        return "zero"
    if vid in lanes:
        vec, i = lanes[vid]
        return f"v{vec}+{i}"
    return f"v{vid}"


def native_ops(roots, ssa=None):
    """The SSA cone of ``roots`` lowered op for op as the 895 lowered it."""
    ops, by_dest, enc, lanes = ssa or load_ssa()
    seen, order = set(), []

    def visit(oid):
        if oid in seen:
            return
        seen.add(oid)
        for p in ops[oid]["dep_ids"]:
            visit(p)
        if isinstance(
            enc.get(oid), tuple
        ):  # ALU-derived constant: its operands' producers
            for p, _lane in enc[oid][2]:
                visit(p)
        order.append(oid)

    for r in roots:
        visit(r)
    out = []
    for oid in order:
        o = ops[oid]
        dst = vname(int(o["dest"][1:].split("_")[0]))
        srcs = tuple(
            lane_name(s["VReg"]["id"], lanes) for s in o["srcs"] if "VReg" in s
        )
        imms = [s["Imm"] for s in o["srcs"] if "Imm" in s]
        opc = o["opcode"]
        if opc == "const_choice" and isinstance(enc[oid], tuple):
            _, sym, operands = enc[oid]
            srcs = tuple(
                f"{vname(int(ops[p]['dest'][1:].split('_')[0]))}+{lane}"
                if lane
                else vname(int(ops[p]["dest"][1:].split("_")[0]))
                for p, lane in operands
            )
            out.append(Op(f"n{oid}", "alu", sym, dst, 1, srcs))
        elif opc == "const_choice":
            if enc[oid] == "const":
                out.append(Op(f"n{oid}", "load", "const", dst, 1, (), imms[0]))
            else:
                out.append(Op(f"n{oid}", "flow", "add_imm", dst, 1, (), imms[0]))
        elif opc == "load":
            out.append(Op(f"n{oid}", "load", "load", dst, 1, srcs))
        elif opc == "vload":
            out.append(Op(f"n{oid}", "load", "vload", dst, VLEN, srcs))
        elif opc == "vbroadcast":
            out.append(Op(f"n{oid}", "valu", "vbroadcast", dst, VLEN, srcs))
        elif o["engine"] == "alu" or (
            o["engine"] == "valu" and o["dest"].endswith("_s")
        ):
            out.append(Op(f"n{oid}", "alu", opc, dst, 1, srcs))
        elif o["engine"] == "valu":
            out.append(Op(f"n{oid}", "valu", opc, dst, VLEN, srcs))
        else:
            raise NotImplementedError(o)
    return out


# ============================================================================
# Expected values: replay the 895 and record what each broadcast writes
# ============================================================================

# (rounds, batch) of the memory images; the 895's by default. A build at another shape reads
# its own shape from the header, so its fragments run on images of that shape (`use_shape`).
SHAPE = {"rounds": 16, "batch": 256}


def use_shape(ssa_path):
    opts = json.loads(Path(ssa_path).read_text()).get("run_options") or {}
    SHAPE.update(rounds=opts.get("rounds", 16), batch=opts.get("batch_size", 256))


def memory_image(seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inp = fp.Input.generate(tree, SHAPE["batch"], SHAPE["rounds"])
    return fp.build_mem_image(tree, inp)


def broadcast_values(kernel=DEFAULT_KERNEL, seed=123, ssa_path=DEFAULT_SSA):
    """SSA op id -> lane-uniform value of each vbroadcast, and of each VALU op in ``extra`` (first lane)."""
    d = json.loads(Path(ssa_path).read_text())
    slot_of = {}
    for o in d["ops"]:
        if o["opcode"] == "vbroadcast" or (
            o["engine"] == "valu" and o["id"] in {p[2] for p in PAIRS}
        ):
            slot_of[(o["cycle"], tuple(o["slot"]))] = o["id"]
    program = json.loads(Path(kernel).read_text())["instrs"]
    m = fp.Machine(memory_image(seed), program, fp.DebugInfo(scratch_map={}), n_cores=1)
    m.enable_pause = m.enable_debug = False
    vals = {}
    orig = m.step

    def step(instr, core):
        pc = core.pc - 1
        for slot in instr.get("valu", ()):
            oid = slot_of.get((pc, tuple(str(x) for x in slot)))
            if oid is None:
                continue
            if slot[0] == "vbroadcast":
                vals[oid] = core.scratch[slot[2]]
            else:  # + d, a, b on vectors: lane 0 (the pairs are lane-uniform)
                vals[oid] = (core.scratch[slot[2]] + core.scratch[slot[3]]) % (2**32)
        orig(instr, core)

    m.step = step
    m.run()
    for (
        base,
        delta,
        high,
    ) in PAIRS:  # high = base + delta (the 895 runs two of these on ALU lanes)
        if base in vals and delta in vals and Path(ssa_path) == DEFAULT_SSA:
            vals[high] = (vals[base] + vals[delta]) % 2**32
    return vals


def record_values(kernel, ssa_path, ids, seed):
    """Replay a native kernel and record lane 0 of what each SSA op in ``ids`` writes.

    Ops the scheduler ran as scalar lanes (VALU shift) are not single slots; a shifted
    ``base + delta`` is recomputed from its recorded operands.
    """
    d = json.loads(Path(ssa_path).read_text())
    ops = {o["id"]: o for o in d["ssa_ops"]}
    program = json.loads(Path(kernel).read_text())["instrs"]
    by_pc = defaultdict(list)
    for o in d["ops"]:
        if o["id"] in ids and o.get("writes"):
            # The kernel may hold pause bundles the schedule does not count: find the slot.
            want = [str(x) for x in o["slot"]]
            pc = next(
                pc
                for pc in range(o["cycle"], min(o["cycle"] + 8, len(program)))
                if want
                in [[str(x) for x in sl] for sl in program[pc].get(o["engine"], ())]
            )
            by_pc[pc].append(o)
    m = fp.Machine(memory_image(seed), program, fp.DebugInfo(scratch_map={}), n_cores=1)
    m.enable_pause = m.enable_debug = False
    vals = {}
    orig = m.step

    pending = []  # writes commit at the end of the cycle: read them at the next step

    def flush(core):
        for o in pending:
            vals[o["id"]] = core.scratch[o["writes"][0]]
        pending.clear()

    def step(instr, core):
        flush(core)
        pending.extend(by_pc.get(core.pc - 1, ()))
        orig(instr, core)

    m.step = step
    m.run()
    flush(m.cores[0])
    by_dest = {
        int(o["dest"][1:].split("_")[0]): o["id"] for o in d["ssa_ops"] if o.get("dest")
    }
    for oid in ids:
        if oid not in vals and ops[oid]["opcode"] == "+":
            a, b = (by_dest[s["VReg"]["id"]] for s in ops[oid]["srcs"])
            vals[oid] = (
                record_values(kernel, ssa_path, {a, b}, seed)[a]
                + record_values(kernel, ssa_path, {a, b}, seed)[b]
            ) % 2**32
    return vals


def pair_roots(ssa_path):
    """(base, high) SSA ids of every cached-level leaf pair a SelectChoice reads: arms whose
    false operand is a vbroadcast (the lane-uniform node table)."""
    d = json.loads(Path(ssa_path).read_text())
    by_dest = {
        int(o["dest"][1:].split("_")[0]): o for o in d["ssa_ops"] if o.get("dest")
    }
    pairs = set()
    for o in d["ssa_ops"]:
        if o["opcode"] != "select_choice":
            continue
        hi, lo = (by_dest.get(s["VReg"]["id"]) for s in o["srcs"][1:3])
        if hi and lo and lo["opcode"] == "vbroadcast":
            pairs.add((lo["id"], hi["id"]))
    return sorted(pairs)


def lowering_pairs_from_build(ssa_path, kernel):
    """Native lowering read from a compiler build (any shape): the cone of its pair arms."""
    ssa = load_ssa(ssa_path)
    roots = [x for pair in pair_roots(ssa_path) for x in pair]
    ops = native_ops(roots, ssa)
    by = {o.name: o for o in ops}
    live = {by[f"n{r}"].dst: f"b:{r}" for r in roots}
    return Lowering(
        "native-build",
        ops,
        live,
        note=f"compiler build {Path(ssa_path).name}: cone of the pair arms",
    )


# ============================================================================
# Lowerings
# ============================================================================


def lowering_native(roots, ssa=None):
    ops = native_ops(roots, ssa)
    by_name = {o.name: o for o in ops}
    live = {by_name[f"n{r}"].dst: r for r in roots}
    return Lowering(
        "native", ops, live, note="895 SSA cone, 895 const/add_imm encodings"
    )


def lowering_staged(roots, ssa=None, windows=1, keep=()):
    """880 form: each broadcast becomes 8 scalar stores of its scalar into a staging window + one vload.

    The staging window is the last 8 words of the index array (idx_p + 248 .. idx_p + 255),
    which the 895 never writes (checked by the memory contract); addresses come from
    idx_p (header word 5) with one ``const`` and 8 ALU adds. ``windows`` > 1 uses further
    8-word windows below it (idx_p + 240 ...), round robin. Broadcast ops listed in ``keep``
    stay broadcasts.
    """
    native = native_ops(roots, ssa)
    ops = [
        o
        for o in native
        if not (
            o.opcode == "vbroadcast"
            and int(o.name[1:]) in roots
            and int(o.name[1:]) not in keep
        )
    ]
    staged = [
        o
        for o in native
        if o.opcode == "vbroadcast"
        and int(o.name[1:]) in roots
        and int(o.name[1:]) not in keep
    ]
    # Staging addresses: idx_p = mem[5] (header word 5, both layouts); window w starts at
    # idx_p + 248 - 8w; lane i at base + i, built as a chain base + 1 + 1 ... on ALU from one
    # const 1 (in the kernel the scalars 1..7 already exist, so only the 8 adds per window and
    # the base constant are new there).
    ops += [
        Op("st_c5", "load", "const", "st_c5", 1, (), 5),
        Op("st_idxp", "load", "load", "st_idxp", 1, ("st_c5",)),
        Op("st_one", "load", "const", "st_one", 1, (), 1),
    ]
    for w in range(windows):
        ops.append(Op(f"st_k{w}", "load", "const", f"st_k{w}", 1, (), 248 - 8 * w))
        ops.append(
            Op(f"st_a{w}_0", "alu", "+", f"st_a{w}_0", 1, ("st_idxp", f"st_k{w}"))
        )
        for i in range(1, VLEN):
            ops.append(
                Op(
                    f"st_a{w}_{i}",
                    "alu",
                    "+",
                    f"st_a{w}_{i}",
                    1,
                    (f"st_a{w}_{i - 1}", "st_one"),
                )
            )
    live = {}
    prev_load = {}
    staging = set()
    for k, b in enumerate(staged):
        w = k % windows
        words = tuple(("idx", 248 - 8 * w + i) for i in range(VLEN))
        staging.update(words)
        after = ((prev_load[w], 0),) if w in prev_load else ()
        names = []
        for i in range(VLEN):
            nm = f"{b.name}_st{i}"
            ops.append(
                Op(
                    nm,
                    "store",
                    "store",
                    None,
                    0,
                    (f"st_a{w}_{i}", b.srcs[0]),
                    mem_write=(words[i],),
                    after=after,
                )
            )
            names.append(nm)
        ld = Op(
            f"{b.name}_vld",
            "load",
            "vload",
            b.dst,
            VLEN,
            (f"st_a{w}_0",),
            mem_read=words,
            after=tuple((n, 1) for n in names),
        )
        ops.append(ld)
        prev_load[w] = ld.name
        live[b.dst] = int(b.name[1:])
    for b in native:
        if b.opcode == "vbroadcast" and int(b.name[1:]) in keep:
            live[b.dst] = int(b.name[1:])
    return Lowering(
        f"880-staged/w{windows}" + (f"/keep{len(keep)}" if keep else ""),
        ops,
        live,
        staging=tuple(sorted(staging)),
        note="vbroadcast -> 8 x store + vload through the index-array tail",
    )


def lowering_pairs_native(ssa=None):
    roots = [p[0] for p in PAIRS] + [p[2] for p in PAIRS]
    ops = native_ops(roots, ssa)
    by = {o.name: o for o in ops}
    live = {by[f"n{b}"].dst: b for b, _d, _h in PAIRS}
    live.update({by[f"n{h}"].dst: h for _b, _d, h in PAIRS})
    return Lowering(
        "native",
        ops,
        live,
        note="895: base = bcast(t0), delta = bcast(t1 - t0), high = base + delta",
    )


def lowering_pairs_high_bcast(ssa=None):
    """high = vbroadcast(t1) directly; the delta (scalar sub + broadcast) is not emitted.

    Valid when every SelectChoice reading the pair lowers to vselect (all 352 do in the 895);
    the FMA form needs the delta, so the compiler must make the delta conditional on an FMA
    choice. Identity: bcast(t0) + bcast(t1 - t0) = bcast(t1) lane-wise mod 2^32.
    """
    ops_all, by_dest, enc, lanes = ssa or load_ssa()
    roots = [p[0] for p in PAIRS]
    ops = native_ops(roots, (ops_all, by_dest, enc, lanes))
    live = {}
    by = {o.name: o for o in ops}
    for b, d, h in PAIRS:
        live[by[f"n{b}"].dst] = b
        sub = ops_all[ops_all[d]["dep_ids"][0]]  # t1 - t0
        t1 = vname(sub["srcs"][0]["VReg"]["id"])
        cone = native_ops([by_dest[int(t1[1:])]["id"]], (ops_all, by_dest, enc, lanes))
        for o in cone:
            if o.name not in by:
                ops.append(o)
                by[o.name] = o
        hi = Op(f"hb{h}", "valu", "vbroadcast", f"hi{h}", VLEN, (t1,))
        ops.append(hi)
        live[hi.dst] = h
    return Lowering("pair-high-bcast", ops, live, note="high = bcast(t1); no delta")


HEADER_PORTABLE = (
    0,
    1,
    2,
    3,
)  # rounds, n_nodes, batch, height: same words in the 7- and 8-word layouts
ALU_FUNCS = {
    "+": lambda a, b: (a + b) % 2**32,
    "-": lambda a, b: (a - b) % 2**32,
    "*": lambda a, b: (a * b) % 2**32,
    "//": lambda a, b: a // b if b else None,
    "<<": lambda a, b: (a << b) % 2**32 if b < 32 else None,
    ">>": lambda a, b: a >> b if b < 32 else None,
    "^": lambda a, b: a ^ b,
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
}


def derivations(header, targets):
    """Two-level ALU derivations of ``targets`` from the portable header words (864 form).

    Returns value -> list of (op, a, b) steps, operands named 'hdr+i' or by value 'k<value>'.
    Values not reachable in two ALU ops are left out (they keep a const / add_imm).
    """
    import itertools

    lvl0 = {header[i]: f"hdr+{i}" for i in HEADER_PORTABLE}
    lvl1 = {}
    for (a, na), (b, nb) in itertools.product(lvl0.items(), repeat=2):
        for op, f in ALU_FUNCS.items():
            r = f(a, b)
            if r is not None and r not in lvl0 and r not in lvl1:
                lvl1[r] = [(op, na, nb)]
    known = {**{v: [] for v in lvl0}, **lvl1}
    name = {**lvl0, **{v: f"k{v}" for v in lvl1}}
    out = {}
    for t in targets:
        if t in known:
            out[t] = known[t]
            continue
        found = None
        for (a, sa), (b, sb) in itertools.product(known.items(), repeat=2):
            for op, f in ALU_FUNCS.items():
                if f(a, b) == t:
                    found = (
                        sa + [x for x in sb if x not in sa] + [(op, name[a], name[b])]
                    )
                    break
            if found:
                break
        if found is not None:
            out[t] = found
    return out


def lowering_header_derived(roots, ssa=None, seed=123, base=None):
    """864 form: one vload of the header (words 0..7) at the start; header pointer loads become
    lanes of it, and every small constant of the cone is derived on ALU from portable header
    words (rounds, n_nodes, batch, height) instead of a ``const`` load or ``add_imm``."""
    native = base.ops if base is not None else native_ops(roots, ssa)
    header = memory_image(seed)[:8]
    targets = sorted(
        {o.imm % 2**32 for o in native if o.opcode in ("const", "add_imm")}
    )
    der = derivations(header, targets)
    by_dst = {o.dst: o for o in native}
    ops = (
        []
        if any(o.dst == "hdr" for o in native)
        else [Op("hdr_vld", "load", "vload", "hdr", VLEN, ("zero",))]
    )
    rename = {}
    made = {}
    for o in native:
        if (
            o.opcode == "load"
            and o.srcs
            and by_dst.get(o.srcs[0])
            and by_dst[o.srcs[0]].opcode in ("const", "add_imm")
            and by_dst[o.srcs[0]].imm < 8
        ):
            rename[o.dst] = f"hdr+{by_dst[o.srcs[0]].imm}"
    for o in native:
        if o.dst in rename:
            continue
        if o.opcode in ("const", "add_imm") and (o.imm % 2**32) in der:
            v = o.imm % 2**32
            if v not in made:
                steps = der[v]
                if not steps:  # a header word itself
                    made[v] = f"hdr+{header.index(v)}"
                for op, a, b in steps:
                    res = ALU_FUNCS[op](value_of(a, header), value_of(b, header))
                    nm = f"k{res}"
                    if nm not in {x.dst for x in ops}:
                        ops.append(Op(f"d{res}", "alu", op, nm, 1, (a, b)))
                    made.setdefault(res, nm)
            rename[o.dst] = made[v]
            continue
        ops.append(o)
    ops = [
        Op(
            o.name,
            o.engine,
            o.opcode,
            o.dst,
            o.width,
            tuple(rename.get(s, s) for s in o.srcs),
            o.imm,
            o.mem_write,
            o.mem_read,
            o.filler,
            o.after,
        )
        for o in ops
    ]
    live = (
        {rename.get(v, v): k for v, k in base.live_outs.items()}
        if base is not None
        else {
            o.dst: int(o.name[1:])
            for o in native
            if o.name[1:].isdigit() and int(o.name[1:]) in roots
        }
    )
    # drop ops whose results nobody reads and that are not live-outs (e.g. the pointer-load addresses)
    while True:
        used = {s.split("+")[0] for x in ops for s in x.srcs}
        dead = [
            o
            for o in ops
            if o.dst and o.dst not in used and o.dst not in live and o.dst != "hdr"
        ]
        if not dead:
            break
        ops = [o for o in ops if o not in dead]
    if base is not None:
        return Lowering(
            base.name + "+header-derived",
            ops,
            live,
            note=base.note + " + ALU-derived small scalars from header words 0..3",
        )
    return Lowering(
        "864-header-derived",
        ops,
        live,
        note="header vload + ALU-derived small constants; big constants keep const/add_imm",
    )


ONES_DERIVATIONS = [  # rule vector-constants (#258, R32): value -> (VALU opcode, operand values)
    (1, "==", ()),
    (2, "+", (1, 1)),
    (3, "+", (1, 2)),
    (9, "*", (3, 3)),
    (16, "<<", (2, 3)),
    (19, "+", (3, 16)),
    (33, "multiply_add", (2, 16, 1)),
    (2**32 - 7, "-", (2, 9)),
    (2**32 - 3, "-", (16, 19)),
    # extension (hash multipliers that are broadcast only): 256 = 16 * 16, 4097 = 16 * 256 + 1, 16896 = 33 << 9
    (256, "*", (16, 16)),
    (4097, "multiply_add", (16, 256, 1)),
    (16896, "<<", (33, 9)),
]


def _dce(ops, live):
    while True:
        used = {s.split("+")[0] for x in ops for s in x.srcs}
        dead = [o for o in ops if o.dst and o.dst not in used and o.dst not in live]
        if not dead:
            return ops
        ops = [o for o in ops if o not in dead]


NINE = {1, 2, 3, 9, 16, 19, 33, 2**32 - 3, 2**32 - 7}
# Per-constant rule (proposal): derive a constant only if its chain is ready (VALU depth from
# cycle 0, + 1) no later than it is first needed when broadcast in the 892 composition kernel
# (W2, plan/justify10): 1 (1 vs 8), 2 (2 vs 25), 3 (3 vs 25), 9 (4 vs 10), 16 (4 vs 11),
# 33 (5 vs 7), -3 (6 vs 38), -7 (5 vs 77) derive; 19 (5 vs 5) ties; 4097 (6 vs 4) and
# 16896 (6 vs 7, but needs 33 and 9 first) and 256 stay broadcasts.
PER_CONSTANT = {1, 2, 3, 9, 16, 19, 33, 2**32 - 3, 2**32 - 7}


def lowering_vector_constants(roots, ssa=None, header_read=False, only=None, name=None):
    """Native cone with rule vector-constants (#258): broadcasts of 1, 2, 3, 9, 16, 19, 33, -3, -7
    become VALU ops rooted at `ones = z == z` (no LOAD/FLOW root); with ``header_read`` (W2,
    #252) the header pointer loads become lanes of one header vload. Other constants unchanged."""
    native = native_ops(roots, ssa)
    by_dst = {o.dst: o for o in native}
    small = {v for v, _, _ in ONES_DERIVATIONS}
    value_of_bcast = {}
    for o in native:
        if (
            o.opcode == "vbroadcast"
            and o.name[1:].isdigit()
            and int(o.name[1:]) in roots
        ):
            src = by_dst.get(o.srcs[0])
            if (
                src is not None
                and src.opcode in ("const", "add_imm")
                and src.imm % 2**32 in small
                and (only is None or src.imm % 2**32 in only)
            ):
                value_of_bcast[o.name] = src.imm % 2**32
    need = set()
    stack = list(value_of_bcast.values())
    deriv = {v: (op, srcs) for v, op, srcs in ONES_DERIVATIONS}
    while stack:
        v = stack.pop()
        if v not in need:
            need.add(v)
            stack.extend(deriv[v][1])
    ops = []
    if header_read:
        ops.append(Op("hdr_vld", "load", "vload", "hdr", VLEN, ("zero",)))
    for v, op, srcs in ONES_DERIVATIONS:
        if v in need:
            operands = (
                ("zero", "zero") if op == "==" else tuple(f"one{s}" for s in srcs)
            )
            ops.append(Op(f"one_op{v}", "valu", op, f"one{v}", VLEN, operands))
    rename = {}
    for o in native:
        if o.name in value_of_bcast:
            rename[o.dst] = f"one{value_of_bcast[o.name]}"
            continue
        if (
            header_read
            and o.opcode == "load"
            and o.srcs
            and by_dst.get(o.srcs[0]) is not None
            and by_dst[o.srcs[0]].opcode in ("const", "add_imm")
            and 0 <= by_dst[o.srcs[0]].imm < 8
        ):
            rename[o.dst] = f"hdr+{by_dst[o.srcs[0]].imm}"
            continue
        ops.append(o)
    ops = [
        Op(
            o.name,
            o.engine,
            o.opcode,
            o.dst,
            o.width,
            tuple(rename.get(x, x) for x in o.srcs),
            o.imm,
            o.mem_write,
            o.mem_read,
            o.filler,
            o.after,
        )
        for o in ops
    ]
    live = {}
    for o in native:
        if o.name[1:].isdigit() and int(o.name[1:]) in roots:
            live[rename.get(o.dst, o.dst)] = int(o.name[1:])
    ops = _dce(ops, set(live) | {"hdr"})
    name = name or ("vector-constants" + ("+header-read" if header_read else ""))
    return Lowering(
        name,
        ops,
        live,
        note="#258 ones-vector constants"
        + (" + #252 header read" if header_read else ""),
    )


def lowering_form_b(roots, ssa=None, seed=123, general_sub=False, ones_seed=False):
    """Form B stages (header lanes as ConstChoice value producers), on top of #258 + header-read:
    each remaining scalar constant takes the first single-op ALU alternative the compiler's
    generator offers over values available earlier in op order (`compute_const_encodings`:
    a + b with both operands at most 512, base << shift with base at most 256, a * b with a in
    2..16 and b at most 256, 0 - x), the header lanes 0..3 being available from the header
    vload. ``general_sub`` (stage c) adds a - b of two available values; ``ones_seed`` (stage b)
    adds the scalar 1 = z == z with no dependency. Constants with no alternative keep their
    load/add_imm."""
    base = lowering_vector_constants(roots, ssa, header_read=True)
    header = memory_image(seed)[:8]
    avail = {0: "zero"}
    for k in range(4):
        avail.setdefault(header[k], f"hdr+{k}")
    ops, rename, derived = [], {}, {}
    if ones_seed:
        ops.append(Op("seed_one", "alu", "==", "seed1", 1, ("zero", "zero")))
        avail.setdefault(1, "seed1")

    def find(v):
        for a in sorted(avail):
            b = v - a
            if 0 <= a <= 512 and 0 <= b <= 512 and b in avail and a <= b:
                return "+", avail[a], avail[b]
        for sh in range(1, 10):
            if (
                v % (1 << sh) == 0
                and 0 < (v >> sh) <= 256
                and (v >> sh) in avail
                and sh in avail
            ):
                return "<<", avail[v >> sh], avail[sh]
        for a in range(2, 17):
            if v % a == 0 and a in avail and v // a in avail and a <= v // a <= 256:
                return "*", avail[a], avail[v // a]
        if general_sub:
            for a in sorted(avail):
                if a > v and (a - v) in avail:
                    return "-", avail[a], avail[a - v]
        return None

    for o in base.ops:
        o = Op(
            o.name,
            o.engine,
            o.opcode,
            o.dst,
            o.width,
            tuple(rename.get(x, x) for x in o.srcs),
            o.imm,
            o.mem_write,
            o.mem_read,
            o.filler,
            o.after,
        )
        if o.opcode in ("const", "add_imm"):
            v = o.imm % 2**32
            if (
                v in avail
                and avail[v] != o.dst
                and not avail[v].startswith("hdr")
                and avail[v] != "zero"
            ):
                rename[o.dst] = avail[v]
                continue
            d = find(v) if v < 2**31 else None
            if d is not None:
                ops.append(Op(o.name, "alu", d[0], o.dst, 1, (d[1], d[2])))
                derived[v] = d
                avail.setdefault(v, o.dst)
                continue
            avail.setdefault(v, o.dst)
        ops.append(o)
    stage = "a" + ("+c" if general_sub else "") + ("+b" if ones_seed else "")
    live = dict(base.live_outs)
    ops = _dce(ops, set(live) | {"hdr"})
    low = Lowering(
        f"form-B({stage})",
        ops,
        live,
        note=f"#258 + #252 + Form B stage {stage}: derived {sorted(derived)}",
    )
    low.derived = derived
    return low


def value_of(name, header):
    if name.startswith("hdr+"):
        return header[int(name[4:])]
    return int(name[1:])


# ============================================================================
# Scheduling, emission, execution
# ============================================================================


@dataclass
class Schedule:
    cycle: dict
    shifted: set = field(default_factory=set)
    makespan: int = 0
    ready: int = 0
    lower_bound: int = 0
    bound_parts: dict = field(default_factory=dict)
    ready_by: dict = field(default_factory=dict)
    pool_by_cycle: list = field(default_factory=list)


def fillers(loads):
    """LOAD background: ``loads`` vloads of the header, scheduled after every fragment op."""
    return [
        Op(f"l{i}", "load", "vload", f"lfill{i % 4}", VLEN, ("zero",), filler=True)
        for i in range(loads)
    ]


def preds_of(ops):
    defn = {o.dst: o.name for o in ops if o.dst}
    preds = defaultdict(list)
    for o in ops:
        for s in o.srcs:
            s = s.split("+")[0]
            if s in defn:
                preds[o.name].append((defn[s], 1))
        preds[o.name].extend(o.after)
    return preds


def topo(names, preds):
    seen, out = set(), []

    def visit(n):
        if n in seen:
            return
        seen.add(n)
        for p, _ in preds[n]:
            visit(p)
        out.append(n)

    for n in names:
        visit(n)
    return out


def schedule(ops, live_outs, pool=0, deadlines=None):
    """List schedule (longest tail first) of ``ops`` plus ``pool`` background lanes.

    The pool models a window in which the kernel has arithmetic for every free lane (the 895
    has no idle lane from cycle 7 on): after the fragment's ops are placed in a cycle, free
    VALU slots take 8 pool lanes each and free ALU slots one each (VALU shifting, split
    across cycles, makes the pool fungible). Filler ops (LOAD background) come last.
    """
    preds = preds_of(ops)
    names = [o.name for o in ops]
    order = {n: i for i, n in enumerate(names)}
    by = {o.name: o for o in ops}
    succ = defaultdict(list)
    for n, ps in preds.items():
        for p, lat in ps:
            succ[p].append((n, lat))
    tail, head = {}, {}

    def t(n):
        if n not in tail:
            tail[n] = 1 + max((lat + t(s) - 1 for s, lat in succ[n]), default=0)
        return tail[n]

    def h(n):
        if n not in head:
            head[n] = max((h(p) + lat for p, lat in preds[n]), default=0)
        return head[n]

    for n in names:
        t(n)
        h(n)
    # latest issue cycle from the live-outs' deadlines (value visible by the 895's first use)
    defn0 = {o.dst: o.name for o in ops if o.dst}
    latest = {n: 10**9 for n in names}
    if deadlines:
        for v, oid in live_outs.items():
            latest[defn0[v]] = min(latest[defn0[v]], deadlines.get(oid, 10**9) - 1)
        for n in reversed(topo(names, preds)):
            for p, lat in preds[n]:
                latest[p] = min(latest[p], latest[n] - lat)
    cycle = {}
    remaining = set(names)
    pool_left = pool
    pool_by_cycle = []
    c = 0
    while remaining or pool_left > 0:
        used = defaultdict(int)
        ready = [
            n
            for n in remaining
            if all(p in cycle and cycle[p] + lat <= c for p, lat in preds[n])
        ]
        ready.sort(key=lambda n: (by[n].filler, latest[n], -tail[n], order[n]))
        for n in ready:
            o = by[n]
            if used[o.engine] < CAPS[o.engine]:
                used[o.engine] += 1
                cycle[n] = c
                remaining.discard(n)
        nv = min(CAPS["valu"] - used["valu"], pool_left // VLEN)
        pool_left -= nv * VLEN
        na = min(CAPS["alu"] - used["alu"], pool_left)
        pool_left -= na
        pool_by_cycle.append((nv, na))
        c += 1
        if c > 100000:
            raise RuntimeError("schedule does not terminate")
    defn = {o.dst: o.name for o in ops if o.dst}
    sch = Schedule(cycle)
    sch.pool_by_cycle = pool_by_cycle
    sch.makespan = c
    sch.ready = max(cycle[defn[v]] for v in live_outs) + 1
    sch.ready_by = {v: cycle[defn[v]] + 1 for v in live_outs}
    count = defaultdict(int)
    for o in ops:
        count[o.engine] += 1
    lanes = sum(o.lanes for o in ops) + pool
    sch.bound_parts = {
        "critical_path": max(h(n) + 1 for n in names),
        "lanes": math.ceil(lanes / (CAPS["alu"] + VLEN * CAPS["valu"])),
    }
    for e, k in count.items():
        sch.bound_parts[e] = math.ceil(k / CAPS[e])
    sch.lower_bound = max(sch.bound_parts.values())
    return sch


POOL_V, POOL_A = VLEN, 3 * VLEN  # pool filler destinations (junk words 8..23, 24..35)


def cpsat_ready(ops, live_outs, horizon, time_limit=10.0):
    """Exact cycles-to-ready of an op list (CP-SAT, 1 worker): every op at one cycle, engine
    capacities per cycle, RAW latency 1, extra ordering edges as given. Returns
    (status, best schedule value, proved lower bound)."""
    from ortools.sat.python import cp_model

    preds = preds_of(ops)
    m = cp_model.CpModel()
    x = {o.name: m.new_int_var(0, horizon - 1, o.name) for o in ops}
    for n, ps in preds.items():
        for p, lat in ps:
            m.add(x[n] >= x[p] + lat)
    by_engine = defaultdict(list)
    for o in ops:
        by_engine[o.engine].append(
            m.new_fixed_size_interval_var(x[o.name], 1, f"i_{o.name}")
        )
    for e, iv in by_engine.items():
        m.add_cumulative(iv, [1] * len(iv), CAPS[e])
    defn = {o.dst: o.name for o in ops if o.dst}
    ready = m.new_int_var(0, horizon, "ready")
    for v in live_outs:
        m.add(ready >= x[defn[v]] + 1)
    m.minimize(ready)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = time_limit
    st = solver.solve(m)
    name = solver.status_name(st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return name, None, None, None
    return (
        name,
        int(solver.objective_value),
        int(solver.best_objective_bound),
        {n: solver.value(v) for n, v in x.items()},
    )


def allocate(ops):
    addr = {"zero": 0}
    nxt = POOL_A + CAPS["alu"]  # words 0..7 stay zero; 8..35 take pool filler results
    for o in ops:
        if o.dst and o.dst not in addr:
            addr[o.dst] = nxt
            nxt += o.width
    if nxt > fp.SCRATCH_SIZE:
        raise RuntimeError(f"fragment needs {nxt} scratch words")
    return addr, nxt


def operand(addr, s):
    base, _, lane = s.partition("+")
    return addr[base] + int(lane or 0)


def emit(ops, sched):
    addr, words = allocate(ops)
    bundles = [
        defaultdict(list) for _ in range(sched.makespan)
    ]  # pool may extend past the last op
    for o in ops:
        b = bundles[sched.cycle[o.name]]
        a = [operand(addr, s) for s in o.srcs]
        if o.filler:
            b["load"].append(("vload", addr[o.dst], a[0]))
        elif o.opcode == "const":
            b["load"].append(("const", addr[o.dst], o.imm % 2**32))
        elif o.opcode == "add_imm":
            b["flow"].append(("add_imm", addr[o.dst], 0, o.imm % 2**32))
        elif o.opcode == "load":
            b["load"].append(("load", addr[o.dst], a[0]))
        elif o.opcode == "vload":
            b["load"].append(("vload", addr[o.dst], a[0]))
        elif o.opcode == "store":
            b["store"].append(("store", a[0], a[1]))
        elif o.opcode == "vbroadcast":
            b["valu"].append(("vbroadcast", addr[o.dst], a[0]))
        elif o.engine == "alu":
            b["alu"].append((o.opcode, addr[o.dst], a[0], a[1]))
        elif o.engine == "valu":
            b["valu"].append((o.opcode, addr[o.dst], *a))
        else:
            raise NotImplementedError(o)
    for c, (nv, na) in enumerate(sched.pool_by_cycle):
        for i in range(nv):
            bundles[c]["valu"].append(("^", POOL_V + VLEN * (i % 2), 0, 0))
        for i in range(na):
            bundles[c]["alu"].append(("^", POOL_A + i, 0, 0))
    out = [{e: list(v) for e, v in b.items()} for b in bundles]
    for b in out:
        for e, slots in b.items():
            assert len(slots) <= CAPS[e], (e, slots)
    return out, addr, words


def execute(lowering, sched, expected, seeds=SEEDS):
    bundles, addr, words = emit(lowering.ops, sched)
    staging_words = set()
    for seed in seeds:
        mem = memory_image(seed)
        idx_p = mem[5]
        staging_words = {idx_p + off for _r, off in lowering.staging}
        before = list(mem)
        m = fp.Machine(list(mem), bundles, fp.DebugInfo(scratch_map={}), n_cores=1)
        m.enable_pause = m.enable_debug = False
        m.run()
        sc = m.cores[0].scratch
        for v, oid in lowering.live_outs.items():
            want = expected[seed][oid]
            got = sc[addr[v] : addr[v] + VLEN]
            if got != [want % 2**32] * VLEN:
                raise AssertionError(
                    f"{lowering.name}: {v} = {got}, expected {want} x 8 (seed {seed})"
                )
        changed = {i for i, (x, y) in enumerate(zip(before, m.mem)) if x != y}
        if not changed <= staging_words:
            raise AssertionError(
                f"{lowering.name}: memory outside staging changed: {sorted(changed)[:8]}"
            )
        if m.cycle != len(bundles):
            raise AssertionError("cycle count mismatch")
    return bundles, words


def issue_counts(bundles):
    c = defaultdict(int)
    for b in bundles:
        for e, s in b.items():
            c[e] += len(s)
    return {e: c[e] for e in CAPS}


def evaluate(lowering, window, expected, deadlines=None, cpsat=False):
    """Schedule and execute one lowering three ways.

    alone: the lowering by itself (cycles-to-ready).
    lane-bound: plus 60 x ``window`` lanes of pool fillers (the arithmetic of a window the
        kernel fills completely; the 895 has no idle lane from cycle 7 on).
    lane+load-bound: plus also 2 x ``window`` LOAD fillers (the 895 also issues a load in
        every LOAD slot of cycles 0..80, and the public kernels in every slot up to ~800).
    The two bound modes bracket the real kernel: there, early LOAD work can slip later, as
    long as the tail absorbs it (65 free LOAD slots in the 895's last 100 cycles).
    """
    out = {"lowering": lowering.name, "note": lowering.note}
    counts = defaultdict(int)
    for o in lowering.ops:
        counts[o.engine] += 1
    out.update(
        lanes=sum(o.lanes for o in lowering.ops),
        issues=dict(counts),
        staging_words=len(lowering.staging),
    )
    modes = (
        ("alone", lowering.ops, 0),
        ("lane-bound", lowering.ops, 60 * window),
        ("lane+load-bound", lowering.ops + fillers(2 * window), 60 * window),
    )
    for mode, ops, pool in modes:
        s = schedule(
            ops, lowering.live_outs, pool, None if mode == "alone" else deadlines
        )
        bundles, words = execute(
            Lowering(lowering.name, ops, lowering.live_outs, lowering.staging),
            s,
            expected,
        )
        out[mode] = {
            "cycles": s.ready if mode == "alone" else s.makespan,
            "lower_bound": s.lower_bound,
            "optimal": s.makespan == s.lower_bound,
            "bound_parts": s.bound_parts,
            "issues": issue_counts(bundles),
            "scratch_words": words,
            "late": sorted(
                v
                for v, c in s.ready_by.items()
                if deadlines and c > deadlines.get(lowering.live_outs[v], 10**9)
            ),
            "checked": f"live-outs vs 895 replay values, memory outside staging unchanged, "
            f"seeds {list(SEEDS)}",
        }
        if mode == "alone" and cpsat:
            status, best, bound, assign = cpsat_ready(
                ops, lowering.live_outs, s.ready + 2
            )
            out[mode]["cpsat"] = {
                "status": status,
                "best": best,
                "bound": bound,
                "how": "CP-SAT, 1 worker, 10 s, fixed op list",
            }
            if best is not None and best < s.ready:
                # execute the CP-SAT schedule too; it becomes the reported one
                cs = Schedule(assign)
                cs.makespan = max(assign.values()) + 1
                defn = {o.dst: o.name for o in ops if o.dst}
                cs.ready = max(assign[defn[v]] for v in lowering.live_outs) + 1
                bundles, words = execute(
                    Lowering(lowering.name, ops, lowering.live_outs, lowering.staging),
                    cs,
                    expected,
                )
                out[mode].update(
                    cycles=cs.ready,
                    issues=issue_counts(bundles),
                    scratch_words=words,
                    schedule="CP-SAT (executed)",
                )
            if status == "OPTIMAL" or best == s.lower_bound:
                out[mode]["optimal"] = True
            out[mode]["lower_bound"] = max(s.lower_bound, bound or 0)
    return out


def all_broadcasts(ssa_path=DEFAULT_SSA):
    d = json.loads(Path(ssa_path).read_text())
    return tuple(o["id"] for o in d["ssa_ops"] if o["opcode"] == "vbroadcast")


def first_use(ssa_path=DEFAULT_SSA):
    """SSA id -> cycle of its first consumer in the 895 (the deadline for its value)."""
    d = json.loads(Path(ssa_path).read_text())
    fu = {}
    for o in d["ssa_ops"]:
        for p in o["dep_ids"]:
            fu[p] = min(fu.get(p, 10**9), o["cycle"])
    for base, delta, high in PAIRS:
        fu.setdefault(high, fu.get(high, 10**9))
    return fu


FRAGMENTS = {
    "addr-arms": "17 address-arm vectors of the 895 (vselect arms and FMA multipliers of d3/d5/d8 steps)",
    "all-broadcasts": "all 38 vbroadcast results of the 895 (hash constants, address arms, cached-level tables)",
    "cached-pairs": "base and high vectors of the 3 cached-level leaf pairs (depth 1 and 2), all selects vselect",
}


def run_fragment(
    name, kernel=DEFAULT_KERNEL, ssa_path=DEFAULT_SSA, cpsat=False, build=None
):
    """``build``: (scheduler JSON, kernel) of a compiler build whose pair arms replace the
    895's as the native side of ``cached-pairs`` (any shape that selects at depths 1 and 2)."""
    ssa = load_ssa(ssa_path)
    expected = {seed: broadcast_values(kernel, seed, ssa_path) for seed in SEEDS}
    deadlines = first_use(ssa_path)
    if name == "addr-arms":
        lows = [
            lowering_native(ADDR_ARMS, ssa),
            lowering_staged(ADDR_ARMS, ssa, windows=1),
            lowering_staged(ADDR_ARMS, ssa, windows=2),
        ]
        roots = ADDR_ARMS
    elif name == "all-broadcasts":
        roots = all_broadcasts(ssa_path)
        lows = [
            lowering_native(roots, ssa),
            lowering_header_derived(roots, ssa),
            lowering_vector_constants(roots, ssa),
            lowering_vector_constants(roots, ssa, header_read=True),
            lowering_header_derived(
                roots, ssa, base=lowering_vector_constants(roots, ssa, header_read=True)
            ),
            lowering_form_b(roots, ssa),
            lowering_form_b(roots, ssa, general_sub=True),
            lowering_form_b(roots, ssa, general_sub=True, ones_seed=True),
            lowering_vector_constants(
                roots, ssa, only=NINE, name="vector-constants (nine)"
            ),
            lowering_vector_constants(
                roots,
                ssa,
                only=PER_CONSTANT,
                name="vector-constants (per-constant rule)",
            ),
        ]
    elif name == "cached-pairs":
        lows = [lowering_pairs_native(ssa), lowering_pairs_high_bcast(ssa)]
        roots = [h for _b, _d, h in PAIRS]
        if build is not None:
            b_ssa, b_kernel = build
            ids = {x for pair in pair_roots(b_ssa) for x in pair}
            want = {b for b, _d, _h in PAIRS} | {h for _b, _d, h in PAIRS}
            for seed in SEEDS:
                got = record_values(b_kernel, b_ssa, ids, seed)
                if sorted(got.values()) != sorted(expected[seed][i] for i in want):
                    raise AssertionError(
                        f"build pair values differ from the 895's (seed {seed})"
                    )
                expected[seed].update({f"b:{i}": v for i, v in got.items()})
            lows = [lowering_pairs_from_build(b_ssa, b_kernel)] + lows
    else:
        raise KeyError(name)
    window = max(deadlines[r] for r in roots)
    return {
        "fragment": name,
        "interface": FRAGMENTS[name],
        "window": window,
        "lowerings": [evaluate(lw, window, expected, deadlines, cpsat) for lw in lows],
    }


def cone_reading(ssa_path, kernel):
    """All-broadcast cone of a compiler build: lanes, issues and cycles-to-ready (list schedule,
    then CP-SAT 1 worker 10 s), executed on images of the build's shape and checked against
    the values the build's own kernel broadcasts."""
    use_shape(ssa_path)
    ssa = load_ssa(ssa_path)
    roots = all_broadcasts(ssa_path)
    low = lowering_native(roots, ssa)
    expected = {
        seed: record_values(kernel, ssa_path, set(roots), seed) for seed in SEEDS
    }
    s = schedule(low.ops, low.live_outs)
    execute(low, s, expected)
    status, best, bound, assign = cpsat_ready(low.ops, low.live_outs, s.ready + 2)
    ready = s.ready
    if best is not None and best < s.ready:
        cs = Schedule(assign)
        cs.makespan = max(assign.values()) + 1
        defn = {o.dst: o.name for o in low.ops if o.dst}
        cs.ready = max(assign[defn[v]] for v in low.live_outs) + 1
        execute(low, cs, expected)
        ready = cs.ready
    counts = defaultdict(int)
    for o in low.ops:
        counts[o.engine] += 1
    return {
        "build": str(ssa_path),
        "broadcasts": len(roots),
        "lanes": sum(o.lanes for o in low.ops),
        "issues": dict(counts),
        "ready": ready,
        "bound": max(s.lower_bound, bound or 0),
        "cpsat": status,
        "checked": f"executed, live-outs vs the build's own broadcast values, seeds {list(SEEDS)}",
    }


ONES_DEPTH = {}  # value -> VALU levels from cycle 0 in the ones-vector chain (ready = depth + 1)
for _v, _op, _srcs in ONES_DERIVATIONS:
    ONES_DEPTH[_v] = 1 + max((ONES_DEPTH[s] for s in _srcs), default=-1)


def lateness(low, sched, deadlines):
    """Per live-out: ready cycle minus the cycle the kernel first uses it (positive = late)."""
    late = {
        v: sched.ready_by[v] - deadlines[oid]
        for v, oid in low.live_outs.items()
        if oid in deadlines
    }
    return {
        "late": sum(1 for x in late.values() if x > 0),
        "lateness": sum(max(0, x) for x in late.values()),
        "max_lateness": max([0, *late.values()]),
    }


def deadline_reading(ssa_path, kernel):
    """The setup rung with per-constant deadlines: the all-broadcast cone of a compiler build,
    lowered four ways (as built; every derivable vector constant from the ones vector; the
    original nine; the per-constant rule), each scheduled earliest-deadline-first on its own and
    scored by lateness against the first use of each constant in the build's own schedule. A
    constant ready after its first use delays the body, whatever the cone's overall ready cycle;
    "ready alone" (the last vector's ready cycle) cannot see that. Executed and checked against
    the build's own broadcast values."""
    use_shape(ssa_path)
    ssa = load_ssa(ssa_path)
    roots = all_broadcasts(ssa_path)
    deadlines = first_use(ssa_path)
    expected = {
        seed: record_values(kernel, ssa_path, set(roots), seed) for seed in SEEDS
    }
    # Per-constant rule: derive v only if its chain is ready no later than its first use.
    base = lowering_native(roots, ssa)
    by = {o.name: o for o in base.ops}
    ops_of = {o.name: o for o in base.ops}
    value_first_use = {}
    for oid in roots:
        o = by.get(f"n{oid}")
        src = (
            ops_of.get(next((x.name for x in base.ops if x.dst == o.srcs[0]), ""), None)
            if o
            else None
        )
        if src is not None and src.opcode in ("const", "add_imm"):
            v = src.imm % 2**32
            value_first_use[v] = min(
                value_first_use.get(v, 10**9), deadlines.get(oid, 10**9)
            )
    rule = {
        v
        for v, fu in value_first_use.items()
        if v in ONES_DEPTH and ONES_DEPTH[v] + 1 <= fu
    }
    lows = [
        base,
        lowering_vector_constants(roots, ssa, name="vector-constants (all)"),
        lowering_vector_constants(
            roots, ssa, only=NINE, name="vector-constants (nine)"
        ),
        lowering_vector_constants(
            roots, ssa, only=rule, name="vector-constants (per-constant rule)"
        ),
    ]
    out = []
    for low in lows:
        sch = schedule(low.ops, low.live_outs, 0, deadlines)
        execute(low, sch, expected)
        counts = defaultdict(int)
        for o in low.ops:
            counts[o.engine] += 1
        out.append(
            {
                "lowering": low.name,
                "lanes": sum(o.lanes for o in low.ops),
                "issues": dict(counts),
                "ready_all": sch.ready,
            }
            | lateness(low, sch, deadlines)
        )
    return {
        "build": str(ssa_path),
        "rule_derives": sorted(v if v < 2**31 else v - 2**32 for v in rule),
        "first_use": {
            str(v if v < 2**31 else v - 2**32): fu
            for v, fu in sorted(value_first_use.items())
        },
        "lowerings": out,
    }


def cp_txt(al):
    c = al.get("cpsat")
    if not c or c["best"] is None:
        return str(al["lower_bound"])
    if c["status"] == "OPTIMAL" or c["best"] == al["lower_bound"]:
        return f"optimal {c['best']}"
    return f"bound {al['lower_bound']}, CP-SAT best {c['best']} not proved"


def markdown(results):
    out = []
    for r in results:
        out += [
            f"\n### {r['fragment']}\n",
            f"{r['interface']}. Window = last first-use cycle in the 895 = "
            f"{r['window']}.\n",
            "| lowering | lanes | ALU | VALU | LOAD | STORE | FLOW | staging words | ready alone (LB) | "
            "lane-bound (LB) | lane+load-bound (LB) | late live-outs |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for lw in r["lowerings"]:
            i = lw["issues"]
            al, lb, ll = lw["alone"], lw["lane-bound"], lw["lane+load-bound"]
            out.append(
                f"| {lw['lowering']} | {lw['lanes']} | {i.get('alu', 0)} | {i.get('valu', 0)} | "
                f"{i.get('load', 0)} | {i.get('store', 0)} | {i.get('flow', 0)} | {lw['staging_words']} | "
                f"{al['cycles']} ({cp_txt(al)}) | {lb['cycles']} ({lb['lower_bound']}) | "
                f"{ll['cycles']} ({ll['lower_bound']}) | {len(lb['late'])} / {len(ll['late'])} |"
            )
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--fragment", choices=sorted(FRAGMENTS), action="append")
    p.add_argument("--json", type=Path)
    p.add_argument(
        "--cpsat",
        action="store_true",
        help="exact cycles-to-ready per lowering (1 worker, 10 s)",
    )
    p.add_argument(
        "--cone-of",
        nargs=2,
        type=Path,
        metavar=("SSA_JSON", "KERNEL"),
        action="append",
        help="cycles-to-ready of the all-broadcast cone of a compiler build (any shape), "
        "executed on images of that shape; repeatable",
    )
    p.add_argument(
        "--deadlines-of",
        nargs=2,
        type=Path,
        metavar=("SSA_JSON", "KERNEL"),
        help="setup rung with per-constant first-use deadlines on a compiler build's cone",
    )
    p.add_argument(
        "--build",
        nargs=2,
        type=Path,
        metavar=("SSA_JSON", "KERNEL"),
        help="cached-pairs: also the pair arms of this compiler build (native-build)",
    )
    a = p.parse_args()
    if a.deadlines_of:
        print(json.dumps(deadline_reading(*a.deadlines_of), indent=1))
        return
    if a.cone_of:
        for ssa_path, kernel in a.cone_of:
            print(json.dumps(cone_reading(ssa_path, kernel)))
        return
    res = [
        run_fragment(f, cpsat=a.cpsat, build=a.build)
        for f in (a.fragment or sorted(FRAGMENTS))
    ]
    if a.json:
        a.json.write_text(json.dumps(res, indent=1))
    print(markdown(res))


if __name__ == "__main__":
    main()
