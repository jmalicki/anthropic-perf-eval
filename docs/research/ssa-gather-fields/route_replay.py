"""Exercise discovered pointer fields as actual full-size native address operands."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random

from discover import Index, destination, families, register
from physical import instrument_records, local, upstream
from recoverable_windows import load_study, inspect, compare
from scripts.inspect_schedule import slot_effects
from scripts.research.frame_provenance import constant, Word, bundle_effect, commit
from verification.scratch_lane_demand import load_demand

N = 1536
V = 8


def check(ok, why):
    if not ok:
        raise ValueError(why)


def effects(bundle):
    writes, reads = set(), set()
    for engine, slots in bundle.items():
        for slot in slots:
            w, r = slot_effects(engine, slot)
            for dest, n in w:
                words = set(range(dest, dest + n))
                check(not (writes & words), "overlapping writes in one bundle")
                writes.update(words)
            for src, n in r:
                reads.update(range(src, src + n))
    return writes, reads


class Extra:
    def __init__(self):
        self.widths = {}
        self.next = 4096

    def reg(self, width=V):
        base = self.next
        self.next += width
        self.widths[base] = width
        return base

    def place(self, tape):
        """Color added values against scratch-version liveness on this straight-line tape."""
        owner = {base + j: base for base, n in self.widths.items() for j in range(n)}
        used = {}
        first, last = {}, {}
        live = set()
        blocked = [0] * len(tape)
        for t in reversed(range(len(tape))):
            w, r = effects(tape[t])
            for j in r | w:
                if j in owner:
                    base = owner[j]
                    first[base] = t
                    last.setdefault(base, t)
            w, r = {i for i in w if i < N}, {i for i in r if i < N}
            # Never borrow an original register on a tick where it is touched.
            # Keep the original live-through values even on otherwise idle ticks.
            blocked[t] = sum(1 << i for i in (live | w | r))
            live = (live - w) | r
        for base in sorted(first, key=lambda b: (first[b], -self.widths[b])):
            width = self.widths[base]
            busy = 0
            for mask in blocked[first[base] : last[base] + 1]:
                busy |= mask
            available = ((1 << N) - 1) & ~busy
            starts = available
            for off in range(1, width):
                starts &= available >> off
            check(starts, f"scratch allocation failed at {first[base]}..{last[base]} for {width} words")
            addr = (starts & -starts).bit_length() - 1
            reservation = ((1 << width) - 1) << addr
            for t in range(first[base], last[base] + 1):
                blocked[t] |= reservation
            for off in range(width):
                used[base + off] = addr + off

        def lower(engine, slot):
            slot = list(slot)
            stop = (
                2
                if engine == "load" and slot[0] == "const"
                else (3 if engine == "flow" and slot[0] == "add_imm" else len(slot))
            )
            for i in range(1, stop):
                slot[i] = used.get(slot[i], slot[i])
                check(0 <= slot[i] < N, "unallocated scratch")
            return slot

        out = [{e: [lower(e, s) for s in slots] for e, slots in b.items()} for b in tape]
        return out, max(mask.bit_length() for mask in blocked)


def certified_packet_families(index, tape, addr, first, last):
    """Match earlier gathers to the prepared table by all-input memory provenance."""
    candidates = [f for f in families(index) if tuple(row.offset for row in f[3]) == (33, 30, 27, 24)]
    requests = defaultdict(list)
    for parent, target, bits, rows in candidates:
        for i in index.gathers[parent]:
            op = index.ops[i]
            requests[op["cycle"]].append((parent, addr(register(op["srcs"][0]))))
    eligible = {p for p, *_ in candidates}
    for tree in (7, 8):
        slab = tree + 2047
        header = [16, 2047, 256, 10, tree, slab, slab + 256] + ([slab + 512] if tree == 8 else [])
        scratch = [constant(0)] * N
        memory = [constant(v) for v in header] + [Word(origin=i) for i in range(tree, slab + 512)]
        for t, b in enumerate(tape[: max(requests) + 1]):
            for parent, a in requests[t]:
                addresses = scratch[a].values
                if parent not in eligible:
                    continue
                if (
                    not first < t <= last
                    or not addresses
                    or any(v < slab + 24 or v > slab + 117 or (v - slab - 24) % 3 for v in addresses)
                ):
                    eligible.remove(parent)
                    continue
                for v in addresses:
                    r = (v - slab - 24) // 3
                    wanted = [Word(origin=tree + q, mask=0xB55A4F09) for q in (63 + 2 * r, 64 + 2 * r, 31 + r)]
                    check(memory[v : v + 3] == wanted, "unproved original payload at a selected row")
            event = bundle_effect(b, scratch, memory, tick=t)
            commit(event, scratch, memory)
    return [f for f in candidates if f[0] in eligible]


def make(archive, retained, *, use_lane_demand=False):
    kernel, report = load_study(archive)
    tape = kernel["instrs"]
    raw = (archive / "native.ssa.json").read_bytes()
    check(sha256(raw).hexdigest() == report["ssa_sha256"], "unexpected SSA")
    ssa = json.loads(raw)
    index = Index(ssa)

    def addr(reg):
        i, w = reg
        return ssa["vreg_to_addr"][f"VReg {{ id: {i}, width: {w.capitalize()} }}"]

    placement = report["placement"]
    first, last = report["first_lookup"] - 1, report["last_lookup"]
    columns = {1: [0], 2: [0, 2], 4: [0, 1, 2, 3]}[retained]
    width = 3 + len(columns)
    groups = certified_packet_families(index, tape, addr, first, last)
    check(len(groups) == 32, "expected 32 matching predecessor packs")
    forms = groups[0][3]
    slab_reg = "s" + str(header_slab_reg(ssa))
    check(
        all(dict(f.terms) == {"previous_address": 4, slab_reg: 0xFFFFFFFD} for _, _, _, fs in groups for f in fs),
        "nonuniform affine table",
    )
    if retained < 4:
        slots = inspect(tape, [16, 2047, 256, 10, 7, 2054, 2310], first + 1, last)
        dense = compare(slots, 32 * width, 512)
        base = dense["tree_offset"]
        placement = dict(base=base, changed_bit=4, new_weight=width * 16, dense_weight=width * 16)
    else:
        slots = report["placement_backing"]
    fields = {}
    for r in range(32):
        pos = (
            placement["base"]
            + width * r
            + ((r >> placement["changed_bit"]) & 1) * (placement["new_weight"] - placement["dense_weight"])
        )
        for j in range(3):
            fields[pos + j] = ("load", 24 + 3 * r + j, 0)
        for j, q in enumerate(columns):
            off = (4 * (24 + 3 * r) + forms[q].offset) & 0xFFFFFFFF
            fields[pos + 3 + j] = ("pointer", off, 0)
    backing = {i: slots[i] for i in fields}
    probe, _ = instrument_records(
        tape, backing, fields, tree_words=2047, slab_words=512, after=first, restore_after=last
    )
    body = [{e: [list(s) for s in ss] for e, ss in b.items()} for b in tape]
    before = defaultdict(list)
    after = defaultdict(list)
    demand = load_demand(tape) if use_lane_demand else None
    eff = [effects(b) for b in tape] if demand is None else []
    extra = Extra()
    zero = extra.reg(1)
    va = extra.reg()
    vb = extra.reg()
    ts = extra.reg(1)
    is_ = extra.reg(1)
    setup = [
        {"load": [["const", ts, 4], ["const", is_, 5]]},
        {"load": [["load", ts, ts], ["load", is_, is_]]},
        {"flow": [["add_imm", ts, ts, placement["base"]]]},
        {"flow": [["add_imm", is_, is_, 24]]},
        {"load": [["const", zero, 0]]},
    ]
    constants = {}
    gap = placement["new_weight"] - placement["dense_weight"]
    slope = width * pow(3, -1, 1 << 32) & 0xFFFFFFFF
    scalar_constants = {}
    if gap:
        setup.append({"valu": [["vbroadcast", va, ts], ["vbroadcast", vb, is_]]})
    for value in (pow(3, -1, 1 << 32), width, gap, placement["changed_bit"]) if gap else (slope,):
        single = extra.reg(1)
        vector = extra.reg()
        setup.extend([{"load": [["const", single, value]]}, {"valu": [["vbroadcast", vector, single]]}])
        constants[value] = vector
        scalar_constants[value] = single
    if not gap:
        multiplier = scalar_constants[slope]
        setup.extend(
            [
                {"alu": [["*", is_, is_, multiplier]]},
                {"alu": [["-", ts, ts, is_]]},
                {"valu": [["vbroadcast", va, ts]]},
            ]
        )
    counts = Counter()
    old_sites = set()
    roots = {}
    for parent, target, bits, forms in groups:
        readers = index.gathers[parent]
        check(all(first < index.ops[i]["cycle"] <= last for i in readers), "lookup outside proven lease")

        def date(r):
            return index.op(r)["cycle"]

        pc = date(parent)
        dest = addr(parent)
        ptr = extra.reg()
        high = extra.reg()
        if gap:
            after[pc].extend(
                [
                    {"valu": [["-", ptr, dest, vb]]},
                    {"valu": [["*", ptr, ptr, constants[pow(3, -1, 1 << 32)]]]},
                    {
                        "valu": [
                            [">>", high, ptr, constants[placement["changed_bit"]]],
                            ["multiply_add", ptr, ptr, constants[7], va],
                        ]
                    },
                    {
                        "valu": [
                            [
                                "multiply_add",
                                ptr,
                                high,
                                constants[placement["new_weight"] - placement["dense_weight"]],
                                ptr,
                            ]
                        ]
                    },
                ]
            )
        else:
            after[pc].append({"valu": [["multiply_add", ptr, dest, constants[slope], va]]})
        fields = {j: extra.reg() for j in columns}
        read_dates = []
        for lane, i in enumerate(readers):
            op = index.ops[i]
            t = op["cycle"]
            read_dates.append(t)
            dest = addr(destination(op))
            old = addr(register(op["srcs"][0]))
            original = ["vload", dest, old]
            check(
                body[t]["load"].count(original) == 1 and old == addr(parent) + lane, "gather physical binding mismatch"
            )
            if demand is not None:
                extra_reads = bool(demand[t, dest] >> 3)
            else:
                live = set(range(dest + 3, dest + V))
                extra_reads = False
                for w, r in eff[t + 1 :]:
                    if live & r:
                        extra_reads = True
                        break
                    live -= w
                    if not live:
                        break
            if extra_reads:
                dest = extra.reg()
                after[t].append({"load": [["vload", dest, ptr + lane]]})
                counts["preserved_padding_reads"] += 1
            else:
                body[t]["load"][body[t]["load"].index(original)] = ["vload", dest, ptr + lane]
                counts["rebound_packet_loads"] += 1
            after[t].append({"alu": [["+", fields[q] + lane, dest + 3 + j, zero] for j, q in enumerate(columns)]})
        h, l = bits
        ht, tt = date(h), date(target)
        check(max(read_dates) <= ht < date(l) < tt, "noncausal selector")
        delta_hi = (forms[2].offset - forms[0].offset) & 0xFFFFFFFF
        delta_lo = (forms[1].offset - forms[0].offset) & 0xFFFFFFFF
        check(
            (forms[3].offset - forms[0].offset) & 0xFFFFFFFF == (delta_hi + delta_lo) & 0xFFFFFFFF,
            "non-affine digit costs",
        )
        if retained == 1:
            if delta_hi not in constants:
                scalar = extra.reg(1)
                vec = extra.reg()
                constants[delta_hi] = vec
                setup += [{"load": [["const", scalar, delta_hi]]}, {"valu": [["vbroadcast", vec, scalar]]}]
            after[ht].append({"valu": [["multiply_add", fields[0], addr(h), constants[delta_hi], fields[0]]]})
        else:
            for j in [0, 1] if retained == 4 else [0]:
                after[ht].append({"flow": [["vselect", fields[j], addr(h), fields[j + 2], fields[j]]]})
        root = addr(target)
        op = index.op(target)
        slot = ["multiply_add", root, *[addr(register(a)) for a in op["srcs"]]]
        check(slot[2] == addr(l) and body[tt]["valu"].count(slot) == 1, "source pointer producer mismatch")
        old_middle = register(op["srcs"][2])
        middle_op = index.op(old_middle)
        middle_bias = register(middle_op["srcs"][2])
        for old in (old_middle, middle_bias):
            old_op = index.op(old)
            code = old_op["opcode"]
            eng = old_op["engine"]
            check((eng, code) in (("valu", "multiply_add"), ("flow", "vselect")), "unrecognized removable producer")
            old_slot = [code, addr(old), *[addr(register(arg)) for arg in old_op["srcs"]]]
            found = [s for s in body[date(old)].get(eng, ()) if s == old_slot]
            check(len(found) == 1, "unknown physical instruction for address operand")
            old_sites.add(id(found[0]))
        if retained != 4:
            check(index.constant(register(op["srcs"][1])) == delta_lo, "low multiplier mismatch")
            body[tt]["valu"][body[tt]["valu"].index(slot)] = ["multiply_add", root, addr(l), slot[3], fields[0]]
            roots.setdefault(tt, []).append(root)
            counts["replaced_producers"] += 1
            continue
        body[tt]["valu"].remove(slot)
        if not body[tt]["valu"]:
            del body[tt]["valu"]
        so = ["vselect", root, addr(l), fields[1], fields[0]]
        w, r = effects(body[tt])
        target_words = set(range(root, root + V))
        check(not (w & target_words), "alternate conflicts with original writes")
        if len(body[tt].get("flow", [])) < 1:
            body[tt].setdefault("flow", []).append(so)
        elif not target_words & r:
            before[tt].append({"flow": [so]})
        elif not w & set(range(addr(l), addr(l) + V)):
            after[tt].append({"flow": [so]})
        else:
            temp = extra.reg()
            before[tt].append({"flow": [["vselect", temp, addr(l), fields[1], fields[0]]]})
            after[tt].append({"alu": [["+", root + j, temp + j, zero] for j in range(V)]})
        roots.setdefault(tt, []).append(root)
        counts["replaced_producers"] += 1
    check(
        counts["replaced_producers"] == 32
        and counts["rebound_packet_loads"] + counts["preserved_padding_reads"] == 256,
        "incomplete source coverage",
    )
    # Remove old address producers only when all physical word versions they
    # define are dead, including implicit scratch alias reads in other groups.
    live = set()
    annotated = []
    for tick, b in enumerate(body):
        annotated += before[tick] + [b] + after[tick]
    for b in reversed(annotated):
        for eng in list(b):
            keep = []
            for slot in b[eng]:
                if id(slot) in old_sites:
                    writes, _ = slot_effects(eng, slot)
                    words = {i for start, n in writes for i in range(start, start + n)}
                    if not words & live:
                        counts[f"dropped_{eng}"] += 1
                        continue
                keep.append(slot)
            if keep:
                b[eng] = keep
            else:
                del b[eng]
        w, r = effects(b)
        live = (live - w) | r
    combined = setup.copy()
    boundaries = {}
    for tick, b in enumerate(body):
        combined += before[tick]
        if b:
            combined.append(b)
        if tick == first:
            combined += probe.overwrite
        combined += after[tick]
        if tick == last:
            combined += probe.restore
        if tick in roots:
            boundaries[tick + 1] = (len(combined), roots[tick])
    result, max_scratch = extra.place(combined)
    check(max_scratch <= ssa["cpsat_scratch_budget"], "violates source scratch limit")
    counts["written_fields"] = 32 * width
    counts["backing_reads"] = len(probe.read_starts)
    return kernel, result, boundaries, dict(counts), max_scratch


def header_slab_reg(ssa):
    # The authenticated full SSA reads its header at entry via the immutable zero.
    op = next(
        o for o in ssa["ssa_ops"] if o["opcode"] == "vload" and o["srcs"] == [{"VReg": {"id": 0, "width": "scalar"}}]
    )
    return ssa["vector_group_lanes"][str(destination(op)[0])][5]


def run(abi, tape, mem, points):
    captures = {}

    class Watch(abi.Machine):
        def step(self, instr, core):
            pc = core.pc
            super().step(instr, core)
            if pc in points:
                captures[pc] = [core.scratch[a : a + V] for a in points[pc]]

    m = Watch(mem[:], tape, debug_info=abi.DebugInfo(scratch_map={}), n_cores=1)
    m.enable_pause = m.enable_debug = False
    m.run()
    return m.mem, captures, m.cycle


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("--fields", type=int, choices=[1, 2, 4], required=True)
    p.add_argument("--lane-demand", action="store_true", help="rebind loads with no demanded padding lanes")
    args = p.parse_args()
    kernel, changed, edges, counts, peak = make(args.archive, args.fields, use_lane_demand=args.lane_demand)
    checks = []
    for abi in (upstream, local):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inp = abi.Input.generate(tree, 256, 16)
            mem = abi.build_mem_image(tree, inp)
            base, old, cycles = run(abi, kernel["instrs"], mem, {k: r for k, (_, r) in edges.items()})
            new, actual, elapsed = run(abi, changed, mem, {p: r for p, r in edges.values()})
            check(base == new, "whole-memory replay differs")
            check(
                len(old) == len(edges)
                and len(actual) == len(edges)
                and all(old[k] == actual[p] for k, (p, _) in edges.items()),
                "pointer pack differs at a rewritten definition",
            )
            ref = mem[:]
            for _ in abi.reference_kernel2(ref, {}):
                pass
            start = mem[6]
            check(new[start : start + 256] == ref[start : start + 256], "wrong final output")
            checks.append(
                dict(
                    header=mem[4],
                    seed=seed,
                    original=cycles,
                    changed=elapsed,
                    pointer_words=sum(len(x) * V for x in old.values()),
                )
            )

    def issues(tape):
        total = Counter()
        for b in tape:
            for eng, ops in b.items():
                total[eng] += len(ops)
        return dict(total)

    print(
        json.dumps(
            dict(
                fields=args.fields,
                original_sha256=sha256(json.dumps(kernel["instrs"], separators=(",", ":")).encode()).hexdigest(),
                changed_sha256=sha256(json.dumps(changed, separators=(",", ":")).encode()).hexdigest(),
                sites=counts,
                highest_used_word_plus_one=peak,
                original=issues(kernel["instrs"]),
                changed=issues(changed),
                replays=checks,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
