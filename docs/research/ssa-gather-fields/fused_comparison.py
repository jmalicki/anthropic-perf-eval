"""Measure consumer routing in a physically built, shared packet layout on the pinned full kernel."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from pathlib import Path
import json
import random

from audit import apply_readout, read_source, readout_patch
from discover import Affine, Index, destination, families, register
from native_d3_tree_compact import build_producer
from physical import local, scratch_words, upstream
from route_replay import Extra, check, effects, run


def shift_successor_biases(index, ssa, groups, body, addr, displacement):
    """Validate the affine compensation on each successor arm before editing shared literals."""
    parents = {target for _, target, _ in groups}
    successors = [item for item in families(index) if item[0] in parents]
    check(len(successors) == len(parents) == 32, "unexpected successor graph")
    changed_ops = list(index.ops)
    intercepts = {}
    for _, target, _, arms in successors:
        middle = index.op(register(index.op(target)["srcs"][2]))
        select = index.op(register(middle["srcs"][2]))
        check(select["opcode"] == "vselect", "unknown shift compensation path")
        for arm in select["srcs"][1:]:
            broadcast = index.op(register(arm))
            subtract = index.op(register(broadcast["srcs"][0]))
            add = index.op(register(subtract["srcs"][0]))
            check(
                (broadcast["opcode"], subtract["opcode"], add["opcode"]) == ("vbroadcast", "-", "+"),
                "unknown affine bias",
            )
            literal = register(add["srcs"][1])
            delta = (dict(arms[0].terms)["previous_address"] * displacement) & 0xFFFFFFFF
            check(intercepts.setdefault(literal, delta) == delta, "inconsistent shared shift")
    edits = []
    for literal, delta in intercepts.items():
        i = index.defs[literal]
        op = index.ops[i]
        check(op["opcode"] == "const_choice" and "Imm" in op["srcs"][0], "bias input is not a literal")
        old = op["srcs"][0]["Imm"]
        new = (old - delta) & 0xFFFFFFFF
        changed_ops[i] = {**op, "srcs": [{"Imm": new}]}
        slots = body[op["cycle"]]["load"]
        slot = ["const", addr(literal), old]
        check(slots.count(slot) == 1, "missing physical address offset")
        edits.append((slots, slots.index(slot), [*slot[:2], new]))
    check(len(edits) == 2, "expected two shared literal changes")
    shifted = Index({**ssa, "ssa_ops": changed_ops})
    for parent, target, bits, old_arms in successors:
        for assignment, expected in zip(product((0, 1), repeat=len(bits)), old_arms, strict=True):
            arm = shifted.arm(target, parent, dict(zip(bits, assignment, strict=True)))
            correction = dict(arm.terms)["previous_address"] * displacement
            check(arm.plus(Affine(correction)) == expected, "failed modular successor identity")
    for slots, i, slot in edits:
        slots[i] = slot


def route(tape, ssa, report, *, fold_suffix=False, bank=False):
    direct = report.get("direct_d5")
    fingerprints = {
        False: "6dc345552adec88410d3d5d9484adaf13b0e4208595c2b2fcaee47cd3ef9986b",
        True: "0d1ca6377b652150ed04382f257a611690ab7e851684e355def0f4467c7802a1",
    }
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    check(type(direct) is bool and sha256(canonical).hexdigest() == fingerprints[direct], "unexpected producer receipt")
    body = build_producer(tape, report)
    apply_readout(body, readout_patch(tape, ssa))
    index = Index(ssa)
    after = defaultdict(list)
    extra = Extra()
    old_sites = set()
    logical_roots = defaultdict(list)
    groups = [
        (p, q, bits)
        for p, q, bits, arms in families(index)
        if [a.offset for a in arms] == [33, 30, 27, 24]
        and index.op(p)["cycle"] > 0
        and all(index.ops[i]["region"]["round"] == 5 for i in index.gathers[p])
    ]

    def addr(reg):
        r, w = reg
        return ssa["vreg_to_addr"][f"VReg {{ id: {r}, width: {w.capitalize()} }}"]

    def orig(r):
        op = index.op(r)
        return op["cycle"], op["engine"], [op["opcode"], addr(r), *[addr(register(s)) for s in op["srcs"]]]

    def locate(r):
        t, e, slot = orig(r)
        check(body[t][e].count(slot) == 1, f"unexpected definition of {r} in bundle {t}")
        return body[t][e][body[t][e].index(slot)]

    # The upstream D3 packet has moved from slab[0] to tree[7]. Its D5
    # address descendants move by four times this distance before conversion.
    sl, scale, shift, zero = (extra.reg(1) for _ in range(4))
    vec_scale, vec_offset, vec_hi, vec_three = (extra.reg() for _ in range(4))
    slope = (4 * pow(3, -1, 1 << 32)) & 0xFFFFFFFF
    setup = [
        {"load": [["const", sl, 5], ["const", scale, slope]]},
        {"load": [["load", sl, sl], ["const", zero, 0]], "valu": [["vbroadcast", vec_scale, scale]]},
        {"flow": [["add_imm", shift, sl, 24 + 4 * (7 - 2047)]]},
        {"alu": [["*", shift, shift, scale]], "load": [["const", scale, 0xFFFFFFFA]]},
        {"alu": [["-", shift, sl, shift]], "valu": [["vbroadcast", vec_hi, scale]], "load": [["const", scale, 3]]},
        {"valu": [["vbroadcast", vec_offset, shift], ["vbroadcast", vec_three, scale]]},
    ]
    if direct:
        setup = [
            {"load": [["const", zero, 0], ["const", scale, 0xFFFFFFFA]]},
            {"valu": [["vbroadcast", vec_hi, scale]], "load": [["const", scale, 3]]},
            {"valu": [["vbroadcast", vec_three, scale]]},
        ]
    if fold_suffix:
        # The next gather consumes the same coordinate multiplied by 4/3 in
        # Z/(2**32). Shifting the input three words changes each bias by four.
        # Change its two shared constants once for all 32 vector groups.
        shift_successor_biases(index, ssa, groups, body, addr, 3)
        if direct:
            setup = [
                {"load": [["const", zero, 0], ["const", scale, 0xFFFFFFFA]]},
                {"valu": [["vbroadcast", vec_hi, scale]]},
            ]
    check(len(groups) == 32, f"expected 32 native predecessor families, got {len(groups)}")
    banks = []
    bind = {}
    if bank:
        intervals = sorted(
            (min(times), max(times), parent)
            for parent, *_ in groups
            for times in [[index.ops[j]["cycle"] for j in index.gathers[parent]]]
        )
        for start, end, parent in intervals:
            owner = next((j for j, last in enumerate(banks) if last < start), len(banks))
            if owner == len(banks):
                banks.append(end)
            else:
                banks[owner] = end
            bind[parent] = owner
        check(len(banks) == 2, "expected two simultaneous transfers")
        tree = extra.reg(1)
        setup.extend([{"load": [["const", tree, 4]]}, {"load": [["load", tree, tree]]}])
        bank_addr = [[extra.reg(1) for _ in range(8)] for _ in banks]
        snapshots = [extra.reg() for _ in banks]
        for j, regs in enumerate(bank_addr):
            setup.extend({"flow": [["add_imm", r, tree, 39 + 8 * j + k]]} for k, r in enumerate(regs))
            setup.append({"load": [["vload", snapshots[j], regs[0]]]})
    anchors = []
    for parent, target, (high, low) in groups:
        compact = extra.reg()
        field = extra.reg()
        pdate = index.op(parent)["cycle"]
        if direct:
            compact = addr(parent)
        else:
            after[pdate].append({"valu": [["multiply_add", compact, addr(parent), vec_scale, vec_offset]]})
        for lane, i in enumerate(index.gathers[parent]):
            op = index.ops[i]
            tick = op["cycle"]
            dest = addr(destination(op))
            slots = body[tick]["load"]
            original = ["vload", dest, addr(parent) + lane]
            check(slots.count(original) == 1, "unexpected physical D5 reader")
            slots[slots.index(original)] = ["vload", dest, compact + lane]
            if bank:
                after[tick].append({"store": [["store", bank_addr[bind[parent]][lane], dest + 3]]})
            else:
                after[tick].append({"alu": [["+", field + lane, dest + 3, zero]]})
        if bank:
            last = max(index.ops[j]["cycle"] for j in index.gathers[parent])
            after[last].append({"load": [["vload", field, bank_addr[bind[parent]][0]]]})
        after[index.op(high)["cycle"]].append({"valu": [["multiply_add", field, addr(high), vec_hi, field]]})
        t, engine, _ = orig(target)
        slot = locate(target)
        # Keep the native logical pointer for subsequent rounds. The D7
        # VLOADs consume the new physical address, three words above it.
        physical = addr(target) if fold_suffix else extra.reg()
        check(
            slot[2] == addr(low) and index.constant(register(index.op(target)["srcs"][1])) == 0xFFFFFFFD,
            "wrong low selector weight",
        )
        body[t][engine][body[t][engine].index(slot)] = ["multiply_add", physical, addr(low), slot[3], field]
        if not fold_suffix:
            after[t].append({"valu": [["-", addr(target), physical, vec_three]]})
        for i in index.gathers[target]:
            op = index.ops[i]
            anchors.append((op["cycle"], addr(register(op["srcs"][0])), addr(target), physical))
        logical_roots[t].append(addr(target))
        middle = register(index.op(target)["srcs"][2])
        old_sites.add(id(locate(middle)))
        old_sites.add(id(locate(register(index.op(middle)["srcs"][2]))))

    # Reversed banks move a D7 read to a different source tick. Match the
    # physical operand by original scratch version, never by nearest address.
    versions = {}
    source_reads = {}
    wanted = {(t, a): (base, phys) for t, a, base, phys in anchors}
    for t, b in enumerate(tape):
        slots = b.get("load", [])
        for i, slot in enumerate(slots):
            if slot[0] == "vload" and (t, slot[2]) in wanted:
                base, phys = wanted[t, slot[2]]
                source_reads[versions[slot[2]], slot[2]] = phys + slot[2] - base
        for word in effects(b)[0]:
            versions[word] = t
    versions = {}
    replaced = 0
    for t, b in enumerate(body):
        for slot in b.get("load", []):
            if slot[0] == "vload" and (versions.get(slot[2]), slot[2]) in source_reads:
                slot[2] = source_reads[versions[slot[2]], slot[2]]
                replaced += 1
        for word in effects(tape[t])[0]:
            versions[word] = t
    check(replaced == 256, f"D7 routing covered {replaced} reads")
    live = set()
    dropped = 0
    for t in reversed(range(len(body))):
        for b in reversed([body[t], *after[t]]):
            for eng in list(b):
                keep = []
                for slot in b[eng]:
                    if id(slot) in old_sites and not (effects({eng: [slot]})[0] & live):
                        dropped += 1
                        continue
                    keep.append(slot)
                if keep:
                    b[eng] = keep
                else:
                    del b[eng]
            w, r = effects(b)
            live = (live - w) | r
    check(dropped == len(old_sites) == 64, "old address producer remained live")
    result = list(setup)
    points = {}
    for t, b in enumerate(body):
        result.extend([b, *after[t]])
        if t in logical_roots:
            points[t + 1] = (len(result), logical_roots[t])
    if bank:
        result.append({"store": [["vstore", regs[0], snap] for regs, snap in zip(bank_addr, snapshots, strict=True)]})
    result, peak = extra.place(result)
    scratch_words(result)
    return result, points, peak


def measure(tape, result, points, *, fold_suffix=False):
    replays = []
    for impl in (local, upstream):
        for seed in (123, 9241):
            random.seed(seed)
            tree = impl.Tree.generate(10)
            inp = impl.Input.generate(tree, 256, 16)
            mem = impl.build_mem_image(tree, inp)
            orig, orig_points, orig_clocks = run(impl, tape, mem, {t: r for t, (_, r) in points.items()})
            changed, observed, clocks = run(impl, result, mem, {p: r for p, r in points.values()})
            check(
                all(
                    observed[p] == [[(x + 3 * fold_suffix) & 0xFFFFFFFF for x in v] for v in orig_points[t]]
                    for t, (p, _) in points.items()
                ),
                "logical D7 address differs",
            )
            refs = mem[:]
            for _ in impl.reference_kernel2(refs, {}):
                pass
            start = mem[6]
            check(changed[start : start + 256] == refs[start : start + 256], "final Values differ from reference")
            check(orig[: mem[5]] == changed[: mem[5]] == mem[: mem[5]], "header or tree was not restored")
            check(orig[start:] == changed[start:], "output or trailing memory differs from native")
            replays.append(
                dict(
                    header=mem[4],
                    seed=seed,
                    original=orig_clocks,
                    changed=clocks,
                    differing_indices_words=sum(a != b for a, b in zip(orig[mem[5] : start], changed[mem[5] : start])),
                )
            )
    return replays


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("producer", type=Path)
    p.add_argument("--fold-suffix", action="store_true")
    p.add_argument("--bank", action="store_true")
    args = p.parse_args()
    tape, ssa = read_source(args.archive)
    result, points, peak = route(
        tape, ssa, json.loads(args.producer.read_bytes()), fold_suffix=args.fold_suffix, bank=args.bank
    )

    def counts(seq):
        return dict(sum((Counter({e: len(slots) for e, slots in b.items()}) for b in seq), Counter()))

    digest = sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    print(
        json.dumps(
            dict(
                original=counts(tape),
                changed=counts(result),
                tape_sha256=digest,
                fold_suffix=args.fold_suffix,
                bank=args.bank,
                peak=peak,
                replays=measure(tape, result, points, fold_suffix=args.fold_suffix),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
