"""Executed start-up and drain fragments: native vs public reference on one interface.

    python -m scripts.research.endpoint_fragments startup --groups 4
    python -m scripts.research.endpoint_fragments drain --groups 8

A fragment is cut from a real tape, rescheduled as compactly as possible (CP-SAT, one
worker, <= 10 s, exact scratch RAW / WAR / WAW edges between the kept ops), turned back into
bundles, **executed on the frozen simulator** and checked. Verdicts compare executed cycles
and idle arithmetic lanes (60 per cycle) of native and reference programs on the same
interface.

**startup/k**: from cold memory, have in scratch (any address) the input-value vectors of
groups 0..k-1 and every constant vector that every compared program builds (hash
constants, shift amounts, multipliers, the root ``[tree[0]] * 8``), chosen by value. The
program is the tape's ops that first produce those roles plus their predecessors.
``native+header`` applies the header-read change (one vload of header words 0..7 through
scratch word 0, readers read its lanes; ``p + 0`` address copies dropped) to the native
fragment. Checked on the seven-word frozen layout; native also on the eight-word local
layout. The 880 and 864 materialise absolute frozen-layout addresses: seven-word only.

**drain/k**: the final hash stage of the last k groups stored: from the stage-4 output
``a`` (a multiply_add result, a live-in) to the value stores, ``out = (a ^ (a >> 16)) ^ C5``
in whatever form the tape uses (VALU or split ALU lanes). Live-ins (``a``, constant vectors,
store addresses) are seeded from a full-tape run; the check is that the stores write what
the tape writes. ``native+fold`` applies W3's round-15 sole-reader fold
``(e ^ u) ^ C5 -> (e ^ C5) ^ u``.

Cycles are executed lengths of these fragments, not bounds on the full kernel.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path

import problem as local
from scripts.research.endpoint_fill import LANES, WIDTH, Op, load_ops
from upstream.tests import frozen_problem as frozen

CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
ROOT = Path(__file__).resolve().parents[2]
SEED = 123
C5 = frozen.HASH_STAGES[5][1]


# ---------------------------------------------------------------------------- machine


def images(seed: int = SEED):
    random.seed(seed)
    forest = frozen.Tree.generate(10)
    inp = frozen.Input.generate(forest, 256, 16)
    return (
        forest,
        inp,
        {
            "frozen7": frozen.build_mem_image(forest, inp),
            "local8": local.build_mem_image(
                local.Tree(forest.height, forest.values), local.Input(inp.indices, inp.values, inp.rounds)
            ),
        },
    )


def run(bundles, mem, scratch_init=None):
    m = frozen.Machine(mem, bundles, frozen.DebugInfo({}), n_cores=frozen.N_CORES)
    m.enable_pause = False
    m.enable_debug = False
    if scratch_init:
        for a, v in scratch_init.items():
            m.cores[0].scratch[a] = v
    m.run()
    return m.cores[0].scratch, m.mem, m.cycle


def bundles_of(ops: list[Op], start: dict[int, int]) -> list[dict]:
    n = 1 + max(start.values(), default=-1)
    out = [defaultdict(list) for _ in range(n)]
    for o in sorted(ops, key=lambda o: (start[o.index], o.index)):
        out[start[o.index]][o.engine].append(list(o.slot))
    return [dict(b) for b in out]


# ---------------------------------------------------------------------------- scheduling


def by_cycle(ops: list[Op]):
    """Ops grouped by issue cycle, in order: a cycle reads before any of its writes."""
    groups = defaultdict(list)
    for o in ops:
        groups[o.cycle].append(o)
    return [sorted(groups[c], key=lambda o: o.index) for c in sorted(groups)]


FOOT: dict[int, tuple[int, int]] = {}  # op index -> [lo, hi) memory words, when resolved


def memory_footprints(ops: list[Op], bundles, mem, upto: int) -> dict[int, tuple[int, int]]:
    """Memory word range every load / store in cycles < `upto` touches on this run (address
    registers read from the tape's scratch at the op's cycle)."""
    foot = {}
    by_c = defaultdict(list)
    for o in ops:
        if o.cycle < upto and o.engine in ("load", "store") and o.slot[0] != "const":
            by_c[o.cycle].append(o)
    for c, group in sorted(by_c.items()):
        scratch, _, _ = run(bundles[:c], mem)
        for o in group:
            name = o.slot[0]
            addr = scratch[o.slot[1] if o.engine == "store" else o.slot[2]]
            if name == "load_offset":
                addr = scratch[o.slot[2] + o.slot[3]]
            width = 8 if name in ("vload", "vstore") else 1
            foot[o.index] = (addr, addr + width)
    return foot


def _may_alias(a: Op, b: Op) -> bool:
    fa, fb = FOOT.get(a.index), FOOT.get(b.index)
    if fa is None or fb is None:
        return True
    return fa[0] < fb[1] and fb[0] < fa[1]


def edges(ops: list[Op]) -> dict[tuple[int, int], int]:
    """Exact scratch edges in tape order (RAW 1, WAR 0, WAW 1), ops read before writes."""
    e: dict[tuple[int, int], int] = {}
    writer, readers = {}, defaultdict(list)
    for group in by_cycle(ops):
        for o in group:
            for a in o.reads:
                if a in writer:
                    e[writer[a], o.index] = max(e.get((writer[a], o.index), 0), 1)
                readers[a].append(o.index)
        for o in group:
            for a in o.writes:
                for r in readers.pop(a, []):
                    if r != o.index:
                        e.setdefault((r, o.index), 0)
                if a in writer:
                    e[writer[a], o.index] = 1
                writer[a] = o.index
    # Main memory: store -> later load latency 1, load -> later store and store -> later
    # store latency 0 (program order), between ops whose resolved footprints overlap
    # (every pair when a footprint is unknown).
    mem_ops = sorted(
        (o for o in ops if o.engine in ("load", "store") and o.slot[0] != "const"), key=lambda o: (o.cycle, o.index)
    )
    for i, a in enumerate(mem_ops):
        for b in mem_ops[i + 1 :]:
            if not (a.engine == "store" or b.engine == "store") or not _may_alias(a, b):
                continue
            if a.engine == "store" and b.engine == "load":
                e[a.index, b.index] = max(e.get((a.index, b.index), 0), 1 if b.cycle > a.cycle else 0)
            elif b.engine == "store":
                e.setdefault((a.index, b.index), 0)
    return e


def compact(ops: list[Op], timeout: float = 10.0) -> tuple[dict[int, int], bool]:
    """Minimum-makespan placement of `ops` under the machine caps (CP-SAT, one worker)."""
    from ortools.sat.python import cp_model

    e = edges(ops)
    horizon = len(ops) + 2
    m = cp_model.CpModel()
    t = {o.index: m.NewIntVar(0, horizon, "") for o in ops}
    for (a, b), lag in e.items():
        m.Add(t[b] >= t[a] + lag)
    for eng, cap in CAPS.items():
        group = [o for o in ops if o.engine == eng]
        if len(group) > cap:
            iv = [m.NewFixedSizeIntervalVar(t[o.index], 1, "") for o in group]
            m.AddCumulative(iv, [1] * len(iv), cap)
    span = m.NewIntVar(0, horizon + 1, "")
    for o in ops:
        m.Add(span >= t[o.index] + 1)
    m.Minimize(span)
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = timeout
    status = s.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("fragment schedule not found")
    return {i: s.Value(v) for i, v in t.items()}, status == cp_model.OPTIMAL


def producers(ops: list[Op]) -> dict[int, dict[int, int]]:
    """Per op, the op that last wrote each word it reads (a cycle reads before it writes)."""
    writer, prod = {}, {}
    for group in by_cycle(ops):
        for o in group:
            prod[o.index] = {a: writer[a] for a in o.reads if a in writer}
        for o in group:
            for a in o.writes:
                writer[a] = o.index
    return prod


def closure(ops: list[Op], targets: set[int]) -> list[Op]:
    """Targets plus every op they read from (scratch RAW, tape order)."""
    writer, prod = {}, {}
    for group in by_cycle(ops):
        for o in group:
            prod[o.index] = {writer[a] for a in o.reads if a in writer}
        for o in group:
            for a in o.writes:
                writer[a] = o.index
    by = {o.index: o for o in ops}
    stores = [o for o in ops if o.engine == "store"]
    keep, stack = set(), list(targets)
    while stack:
        i = stack.pop()
        if i not in keep:
            keep.add(i)
            stack.extend(prod[i])
            if by[i].engine == "load" and by[i].slot[0] != "const":
                # A load may read what an earlier store wrote (864 broadcasts through memory).
                stack.extend(s.index for s in stores if s.cycle < by[i].cycle and _may_alias(s, by[i]))
    return [o for o in ops if o.index in keep]


# ---------------------------------------------------------------------------- start-up


def find_vec(scratch, values) -> int | None:
    n = len(values)
    for a in range(len(scratch) - n + 1):
        if scratch[a : a + n] == values:
            return a
    return None


def startup_roles(forest, inp, groups: int) -> dict[str, list[int]]:
    roles = {f"values[{g}]": inp.values[8 * g : 8 * g + 8] for g in range(groups)}
    consts = {s[1] for s in frozen.HASH_STAGES} | {s[4] for s in frozen.HASH_STAGES}
    consts |= {1 + (1 << s[4]) for s in frozen.HASH_STAGES if s[0] == "+" and s[2] == "+"}
    for c in sorted(consts):
        roles[f"const {c}"] = [c] * 8
    roles["root"] = [forest.values[0]] * 8
    return roles


def first_producers(ops: list[Op], bundles, mem, roles, horizon: int = 60):
    """For each role present by cycle `horizon`, the op that wrote it at its first presence."""
    found = {}
    for t in range(1, horizon + 1):
        scratch, _, _ = run(bundles[:t], mem)
        for name, vec in roles.items():
            if name in found:
                continue
            a = find_vec(scratch, vec)
            if a is not None:
                last = set()
                for w in range(a, a + len(vec)):
                    writers = [o for o in ops if o.cycle < t and w in o.writes]
                    if writers:  # a word never written reads the initial 0
                        last.add(max(writers, key=lambda o: o.cycle).index)
                found[name] = (t, a, last)
    return found


def header_read(frag: list[Op]) -> list[Op]:
    """The header-read change on a lifted fragment: one vload of words 0..7 through scratch
    word 0 replaces the scalar header loads; their readers read the lane; `p + 0` address
    copies are dropped (their readers read p)."""
    by_cycle = sorted(frag, key=lambda o: (o.cycle, o.index))
    used = {a for o in frag for a in o.reads + o.writes}
    prod = producers(frag)
    base = next(a for a in range(1, 1536 - 8) if not any(a + k in used for k in range(8)))
    lane = {}  # (op index of the header load) -> lane word
    out = []
    for o in by_cycle:
        k = literal_of(frag, prod, o, o.slot[2]) if o.slot[0] == "load" else None
        if k in range(0, 8):
            lane[o.index] = (o.slot[1], base + k)
            continue
        out.append(o)
    vload = Op(-1, 0, "load", ["vload", base, 0], [0], list(range(base, base + 8)))
    # Readers of a removed load's result read the lane (until the word is rewritten).
    renamed = []
    live = {}
    for o in sorted([vload] + out, key=lambda o: (o.cycle, o.index)):
        slot = list(o.slot)
        for pos in read_positions(o):
            if slot[pos] in live:
                slot[pos] = live[slot[pos]]
        reads = [live.get(a, a) for a in o.reads]
        for a in o.writes:
            live.pop(a, None)
        renamed.append(Op(o.index, o.cycle, o.engine, slot, reads, o.writes))
        for i, (dest, word) in lane.items():
            if o is vload:
                live[dest] = word
    # Address copies `+ d, p, 0` read only as addresses.
    readers = defaultdict(list)
    for o in renamed:
        for pos in read_positions(o):
            readers[o.slot[pos]].append((o, pos))
    final, forward = [], {}
    for o in renamed:
        s = o.slot
        if (
            o.engine == "alu"
            and s[0] == "+"
            and s[3] == 0
            and readers[s[1]]
            and all(
                (r.slot[0] in ("load", "vload") and pos == 2) or (r.slot[0] in ("store", "vstore") and pos == 1)
                for r, pos in readers[s[1]]
            )
        ):
            forward[s[1]] = s[2]
            continue
        final.append(o)
    result = []
    for o in final:
        slot = list(o.slot)
        for pos in read_positions(o):
            slot[pos] = forward.get(slot[pos], slot[pos])
        result.append(Op(o.index, o.cycle, o.engine, slot, [forward.get(a, a) for a in o.reads], o.writes))
    return result


def literal_of(frag: list[Op], prod, o: Op, word: int):
    """Value of `word` as `o` reads it, if a `const` or an `add_imm` from zero wrote it
    (by the op's actual producer: the source tapes reuse registers for other literals)."""
    w = prod[o.index].get(word)
    if w is None:
        return None
    src = next(x for x in frag if x.index == w)
    if src.slot[0] == "const":
        return src.slot[2]
    if src.slot[0] == "add_imm" and src.slot[2] == 0 and prod[src.index].get(0) is None:
        return src.slot[3]
    return None


def vector_constants_ops(frag: list[Op]) -> list[Op]:
    """NW-B's candidate (constants from a ones vector, endpoint-fill section 2) on a lifted
    fragment: `vbroadcast` of a small literal becomes VALU ops from `ones = (z == z)`; the
    literal load or immediate is kept only if something else reads it."""
    from scripts.research.endpoint_fill import _cheap_derivations

    prod = producers(frag)
    value = {o.index: literal_of(frag, prod, o, o.slot[2]) for o in frag if o.slot[0] == "vbroadcast"}
    bcs = [o for o in frag if o.slot[0] == "vbroadcast" and value[o.index] is not None and abs(value[o.index]) <= 1024]
    deriv = _cheap_derivations({value[o.index] for o in bcs}, True, zero=False)
    used = {a for o in frag for a in o.reads + o.writes}
    nxt = [max(used) + 1]
    made: dict[int, int] = {}
    new_ops: list[Op] = []
    idx = [-1000]

    def vec(v):
        if v not in made:
            _, name, *args = deriv[v]
            dest = nxt[0]
            nxt[0] += 8
            if name == "==":
                slot, reads = ["==", dest, 0, 0], list(range(0, 8))
            else:
                srcs = [vec(a) for a in args]
                slot, reads = [name, dest, *srcs], [w for s in srcs for w in range(s, s + 8)]
            idx[0] -= 1
            # Tape order only (producers before readers); the schedule comes from compaction.
            new_ops.append(Op(idx[0], -10 + deriv[v][0], "valu", slot, reads, list(range(dest, dest + 8))))
            made[v] = dest
        return made[v]

    out = []
    rename = {}
    for o in frag:
        if o in bcs and value[o.index] in deriv:
            rename[o.slot[1]] = vec(value[o.index])
            continue
        out.append(o)
    # Readers of a replaced broadcast read the derived vector (whole-vector operands).
    final = []
    for o in out:
        slot = list(o.slot)
        reads = list(o.reads)
        for pos in read_positions(o):
            if slot[pos] in rename and operand_width(o, pos) == 8:
                old, new = slot[pos], rename[slot[pos]]
                slot[pos] = new
                reads = [new + (r - old) if old <= r < old + 8 else r for r in reads]
        final.append(Op(o.index, o.cycle, o.engine, slot, reads, o.writes))
    return new_ops + final


def offset_chains_ops(frag: list[Op]) -> list[Op]:
    """Address adds `+ d, B, K` (K a literal multiple of 8, same base B) rebased on an
    earlier address of B: d = d' + p, p the largest power of two with K - p another offset
    of B (or 0, then d = B + p). Only literals that are powers of two stay read; the rest
    lose their readers. The 880 builds its value pointers by increments the same way."""
    prod = producers(frag)
    sites = defaultdict(dict)  # (base producer, base word) -> offset -> op
    pow_reg = {}
    for o in sorted(frag, key=lambda o: (o.cycle, o.index)):
        if o.engine != "alu" or o.slot[0] != "+":
            continue
        for b_pos, k_pos in ((2, 3), (3, 2)):
            k = literal_of(frag, prod, o, o.slot[k_pos])
            base_w = prod[o.index].get(o.slot[b_pos])
            if k and k > 0 and k % 8 == 0 and base_w is not None and literal_of(frag, prod, o, o.slot[b_pos]) is None:
                sites[base_w, o.slot[b_pos]].setdefault(k, o)
                if k & (k - 1) == 0:
                    pow_reg.setdefault(k, o.slot[k_pos])
                break
    new = {}
    for (_, base), offs in sites.items():
        for k, o in sorted(offs.items()):
            p = 1 << (k.bit_length() - 1)
            while p >= 8 and (k - p) not in offs and k - p != 0:
                p >>= 1
            if p < 8 or k - p == 0 or p not in pow_reg:
                continue
            prev = offs[k - p]
            slot = ["+", o.slot[1], prev.slot[1], pow_reg[p]]
            new[o.index] = Op(o.index, o.cycle, o.engine, slot, [prev.slot[1], pow_reg[p]], o.writes)
    return [new.get(o.index, o) for o in frag]


def read_positions(o: Op) -> list[int]:
    """Slot positions that are scalar read addresses (vector operands are base addresses)."""
    name = o.slot[0]
    if o.engine == "alu":
        return [2, 3]
    if o.engine == "valu":
        return list(range(2, len(o.slot)))
    if name in ("load", "vload"):
        return [2]
    if name == "add_imm":
        return [2]
    if name in ("select", "vselect"):
        return [2, 3, 4]
    if o.engine == "store":
        return [1, 2]
    return []


def startup(groups: int, timeout: float, exact_memory: bool = True) -> list[dict]:
    forest, inp, mems = images()
    tapes = {
        "native": ROOT / "artifacts/endpoint/895.kernel.json",
        "880": ROOT / "artifacts/public-kernels/880.kernel.json",
        "864": ROOT / "artifacts/public-kernels/864.kernel.json",
    }
    roles = startup_roles(forest, inp, groups)
    found = {}
    for name, path in tapes.items():
        bundles = json.loads(path.read_text())["instrs"]
        bundles = [b for b in bundles if b.get("flow") != [["pause"]]]
        ops = load_ops(str(path))
        found[name] = (ops, first_producers(ops, bundles, mems["frozen7"], roles))
    common = set(roles)
    for _, f in found.values():
        common &= set(f)
    rows = []
    for name, (ops, f) in found.items():
        FOOT.clear()
        if exact_memory:
            bundles = [b for b in json.loads(tapes[name].read_text())["instrs"] if b.get("flow") != [["pause"]]]
            FOOT.update(memory_footprints(ops, bundles, mems["frozen7"], max(f[r][0] for r in common) + 1))
            FOOT[-1] = (0, 8)  # the header vload of header_read
        targets = set().union(*(f[r][2] for r in common))
        frag = closure(ops, targets)
        variants = [(name, frag)]
        if name == "native":
            header = closure(header_read(frag), targets | {-1})
            variants.append(("native+header", header))
            derived = vector_constants_ops(header)
            alone = vector_constants_ops(frag)
            present_alone = {o.index for o in alone}
            variants.append(
                (
                    "native+vconst (NW-B)",
                    closure(alone, (targets | {o.index for o in alone if o.index <= -1000}) & present_alone),
                )
            )
            present = {o.index for o in derived}
            keep = (targets | {-1} | {o.index for o in derived if o.index <= -1000}) & present
            variants.append(("native+header+vconst (NW-B)", closure(derived, keep)))
            chained = offset_chains_ops(closure(derived, keep))
            variants.append(("native+header+vconst+chains", closure(chained, keep & {o.index for o in chained})))
        for vname, vops in variants:
            # Single assignment on fresh words (cold start: every live-in is an initial 0).
            vops, _ = rename_fragment(vops, [], mems["frozen7"], producers(vops))
            start, optimal = compact(vops, timeout)
            prog = bundles_of(vops, start)
            layouts = ["frozen7", "local8"] if vname.startswith("native") else ["frozen7"]
            checks = {}
            for lay in layouts:
                scratch, _, _ = run(prog, mems[lay])
                checks[lay] = all(find_vec(scratch, roles[r]) is not None for r in common)
            lanes = sum(LANES.get(o.engine, 0) for o in vops)
            rows.append(
                {
                    "fragment": f"startup/{groups}",
                    "program": vname,
                    "ops": len(vops),
                    "cycles": len(prog),
                    "optimal": optimal,
                    "tape_ready": max(f[r][0] for r in common),
                    "arith_lanes": lanes,
                    "idle_lanes": WIDTH * len(prog) - lanes,
                    "loads": sum(o.engine == "load" for o in vops),
                    "flows": sum(o.engine == "flow" for o in vops),
                    "checked": checks,
                }
            )
    return rows, sorted(common)


# ---------------------------------------------------------------------------- drain


def drain_fragment(ops: list[Op], groups: int):
    """Last `groups` final value vstores and their final-stage chain back to the stage-4
    multiply_add outputs (live-ins)."""
    order = sorted(ops, key=lambda o: (o.cycle, o.index))
    writer, prod = {}, {}
    for group in by_cycle(ops):
        for o in group:
            prod[o.index] = {a: writer[a] for a in o.reads if a in writer}
        for o in group:
            for a in o.writes:
                writer[a] = o.index
    by = {o.index: o for o in ops}
    stores = [o for o in order if o.slot[0] == "vstore"][-groups:]
    keep = set()
    stack = [s.index for s in stores]
    while stack:
        i = stack.pop()
        if i in keep:
            continue
        keep.add(i)
        o = by[i]
        data = o.reads if o.engine != "store" else o.reads[1:]  # store address is a live-in
        for a in data:
            p = prod[i].get(a)
            if p is None:
                continue
            po = by[p]
            if po.slot[0] in ("^", ">>") and po.engine in ("alu", "valu"):
                stack.append(p)
    return [by[i] for i in sorted(keep)], stores, prod, by


def operand_width(o: Op, pos: int) -> int:
    if o.engine == "valu" and o.slot[0] != "vbroadcast":
        return 8
    if o.slot[0] == "vstore" and pos == 2:
        return 8
    if o.slot[0] == "vselect":
        return 8
    return 1


def rename_fragment(frag: list[Op], bundles, mem, prod) -> tuple[list[Op], dict[int, int]]:
    """Put the fragment in single assignment on fresh scratch: every value an op of the
    fragment produces gets its own words (a vector assembled from split ALU lanes gets one
    contiguous block), and every live-in operand gets its own block seeded with what the
    tape's scratch holds when the reading op issues. Register reuse in the source tape then
    adds no false WAR / WAW edges, so the compaction compares op graphs, not allocations.
    Returns the renamed ops and the seed {word: value}."""
    ids = {o.index for o in frag}
    by = {o.index: o for o in frag}
    nxt = [1]

    def block(n):
        b = nxt[0]
        nxt[0] += n
        if nxt[0] > 1536:
            raise RuntimeError("fragment does not fit in scratch")
        return b

    loc: dict[tuple[int, int], int] = {}  # (producer op, tape word) -> fragment word
    # Vector operands assembled by several producers fix a contiguous block first.
    for o in sorted(frag, key=lambda o: (o.cycle, o.index)):
        for pos in read_positions(o):
            w = operand_width(o, pos)
            words = range(o.slot[pos], o.slot[pos] + w)
            producers = [prod[o.index].get(x) for x in words]
            if w == 8 and all(p in ids for p in producers) and len(set(producers)) > 1:
                if not any((p, x) in loc for p, x in zip(producers, words)):
                    b = block(8)
                    for k, (p, x) in enumerate(zip(producers, words)):
                        loc[p, x] = b + k
    for o in sorted(frag, key=lambda o: (o.cycle, o.index)):
        if o.writes and (o.index, o.writes[0]) not in loc:
            b = block(len(o.writes))
            for k, x in enumerate(o.writes):
                loc.setdefault((o.index, x), b + k)
    seeds = defaultdict(list)
    live_in: dict[tuple, int] = {}
    out = []
    for o in sorted(frag, key=lambda o: (o.cycle, o.index)):
        slot = list(o.slot)
        reads = []
        for pos in read_positions(o):
            w = operand_width(o, pos)
            words = list(range(o.slot[pos], o.slot[pos] + w))
            producers = [prod[o.index].get(x) for x in words]
            if all(p in ids for p in producers):
                new = [loc[p, x] for p, x in zip(producers, words)]
                if new != list(range(new[0], new[0] + w)):
                    raise ValueError(f"non-contiguous operand after renaming: {o.slot}")
            elif not any(p in ids for p in producers):
                key = (tuple(producers), tuple(words))  # one block per live-in value version
                if key not in live_in:
                    b = block(w)
                    live_in[key] = b
                    seeds[o.cycle].extend(zip(range(b, b + w), words))
                new = list(range(live_in[key], live_in[key] + w))
            else:
                raise ValueError(f"operand mixes live-in and fragment lanes: {o.slot}")
            slot[pos] = new[0]
            reads += new
        if o.engine != "store" and o.writes:
            slot[1] = loc[o.index, o.writes[0]]
        writes = [loc[o.index, x] for x in o.writes]
        out.append(Op(o.index, o.cycle, o.engine, slot, reads, writes))
    init = {}
    for c, items in sorted(seeds.items()):
        scratch, _, _ = run(bundles[:c], mem)
        for fresh, x in items:
            init[fresh] = scratch[x]
    return out, init


def fold(frag: list[Op]) -> list[Op]:
    """W3's fold on a drain fragment: X = Y ^ K (K the C5 vector), Y = A ^ T, T = A >> s,
    Y read only by X  ->  Y = A ^ K, X = Y ^ T. Lane-exact (VALU or split ALU lanes)."""
    out = {o.index: o for o in frag}
    writer = {}
    readers = defaultdict(list)
    for o in sorted(frag, key=lambda o: (o.cycle, o.index)):
        for a in o.reads:
            readers[a].append(o.index)
        for a in o.writes:
            writer[a] = o.index
    n = 0
    for x in frag:
        if x.slot[0] != "^":
            continue
        _, xd, y_reg, k_reg = x.slot
        for y_reg, k_reg in ((x.slot[2], x.slot[3]), (x.slot[3], x.slot[2])):
            y = out.get(writer.get(y_reg))
            if y is None or y.slot[0] != "^" or y.cycle >= x.cycle:
                continue
            a_reg, t_reg = y.slot[2], y.slot[3]
            t = out.get(writer.get(t_reg))
            if t is None or t.slot[0] != ">>":
                a_reg, t_reg = t_reg, a_reg
                t = out.get(writer.get(t_reg))
            if t is None or t.slot[0] != ">>" or t.slot[2] != a_reg or k_reg in y.reads:
                continue
            if set(readers[y.slot[1]]) != {x.index}:  # sole reader
                continue
            out[y.index] = Op(
                y.index,
                y.cycle,
                y.engine,
                [y.slot[0], y.slot[1], a_reg, k_reg],
                list(dict.fromkeys(_words(y.engine, a_reg) + _words(y.engine, k_reg))),
                y.writes,
            )
            out[x.index] = Op(
                x.index,
                x.cycle,
                x.engine,
                [x.slot[0], xd, y_reg, t_reg],
                list(dict.fromkeys(_words(x.engine, y_reg) + _words(x.engine, t_reg))),
                x.writes,
            )
            n += 1
            break
    return list(out.values()), n


def _words(engine: str, a: int) -> list[int]:
    return list(range(a, a + 8)) if engine == "valu" else [a]


def drain(groups: int, timeout: float) -> list[dict]:
    _, _, mems = images()
    tapes = {
        "native": ROOT / "artifacts/endpoint/895.kernel.json",
        "880": ROOT / "artifacts/public-kernels/880.kernel.json",
        "864": ROOT / "artifacts/public-kernels/864.kernel.json",
    }
    rows = []
    for name, path in tapes.items():
        bundles = [b for b in json.loads(path.read_text())["instrs"] if b.get("flow") != [["pause"]]]
        ops = load_ops(str(path))
        frag0, stores, prod, by = drain_fragment(ops, groups)
        variants = [(name, lambda ops: (ops, 0))]
        if name == "native":
            variants.append(("native+fold", fold))
        layouts = ["frozen7", "local8"] if name == "native" else ["frozen7"]
        for vname, transform in variants:
            checks, result, sites = {}, None, 0
            for lay in layouts:
                lay_bundles = bundles
                _, final_mem, _ = run(lay_bundles, mems[lay])
                vops, init = rename_fragment(frag0, lay_bundles, mems[lay], prod)
                vops, sites = transform(vops)
                renamed = {o.index: o for o in vops}
                addrs = [init.get(renamed[s.index].slot[1]) for s in stores]
                if result is None:
                    result = compact(vops, timeout) + (vops,)
                start, optimal, _ = result
                prog = bundles_of(vops, start)
                _, out_mem, _ = run(prog, [0] * len(final_mem), init)
                checks[lay] = all(a is not None and out_mem[a : a + 8] == final_mem[a : a + 8] for a in addrs)
            vops = result[2]
            lanes = sum(LANES.get(o.engine, 0) for o in vops)
            rows.append(
                {
                    "fragment": f"drain/{groups}",
                    "program": vname + (f" ({sites} sites)" if sites else ""),
                    "ops": len(vops),
                    "cycles": 1 + max(result[0].values()),
                    "optimal": result[1],
                    "arith_lanes": lanes,
                    "idle_lanes": WIDTH * (1 + max(result[0].values())) - lanes,
                    "checked": checks,
                }
            )
    return rows


def verdicts(rows: list[dict]) -> list[str]:
    native = [r for r in rows if r["program"].startswith("native")]
    refs = [r for r in rows if not r["program"].startswith("native")]
    out = []
    for n in native:
        for r in refs:
            d = n["cycles"] - r["cycles"]
            v = "MATCH" if d == 0 else (f"LOSE by {d}" if d > 0 else f"BEAT by {-d}")
            out.append(
                f"{n['fragment']}: {n['program']} vs {r['program']}: {v} "
                f"(cycles {n['cycles']} vs {r['cycles']}, idle lanes {n['idle_lanes']} vs {r['idle_lanes']})"
            )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("which", choices=["startup", "drain"])
    ap.add_argument("--groups", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--json")
    ap.add_argument(
        "--conservative-memory",
        action="store_true",
        help="startup: order every store before every later load (no address resolution)",
    )
    args = ap.parse_args()
    if args.which == "startup":
        rows, common = startup(args.groups, args.timeout, not args.conservative_memory)
        print("interface roles:", ", ".join(common))
    else:
        rows = drain(args.groups, args.timeout)
    for r in rows:
        print(json.dumps(r))
    for v in verdicts(rows):
        print(v)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
