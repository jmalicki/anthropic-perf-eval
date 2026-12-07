"""Consume individually located record fields at scalar address-add instructions."""

import argparse
from collections import Counter, defaultdict
import importlib
import json
from pathlib import Path
import sys

import z3

import build
from pure_replay import replay
from verification.scratch_lane_demand import load_demand


def rewrite(migrate, count):
    anchor, pred, delta = z3.BitVecs("anchor pred delta", 32)
    for before, after in (
        (
            z3.If(pred != 0, anchor - 8, anchor) + delta,
            anchor + (delta + z3.If(pred != 0, z3.BitVecVal(-8, 32), z3.BitVecVal(0, 32))),
        ),
        ((pred * -8 + anchor) + delta, anchor + (delta + pred * -8)),
    ):
        solver = z3.Solver()
        solver.add(before != after)
        assert solver.check() == z3.unsat
    vm, horizon, _, (stock, _, _, _) = build.construct(migrate, bank_alu=True, keep_versions=True, scalar_raw=True)
    source, dates, middle, middle_dates, _ = build.rewrite_tables(migrate)
    assert source == stock
    clocks = build.substitute_clock(source, dates, middle, middle_dates)
    graph = build.G

    def key(ref):
        t, e, i = build.id_of(stock, dates, ref)
        return clocks[t], e, i

    def field(ref, number):
        return build.operand(vm.instructions[key(ref)], number)

    _, donors, banks, stores, _ = build.original_roles()
    deps, _, _ = build.base.merge_profiles(build.s.profiles)
    masks = load_demand(build.base.tape)
    lows = sorted(build.base.source_sites(build.base.tape))
    highs = {lo: graph.version(lo, graph.slots[lo][-1]) for lo in lows}
    singles = [hi for hi in highs.values() if graph.slots[hi][0] == "multiply_add"]
    assert len(lows) == 32 and len(singles) == 6
    # Check the coefficient and both alternative anchor fields across the complete
    # finite address domain of the input tape under each header convention.
    donor_at = defaultdict(list)
    for r in donors:
        t, e, i = build.id_of(stock, dates, r)
        donor_at[t].append(stock[t][e][i])
    coeff_at = defaultdict(list)
    for r in singles:
        t, e, i = build.id_of(stock, dates, r)
        coeff_at[t].append(stock[t][e][i][3])
    for header in (7, 8):
        found = set()

        def inspect(t, regs, mem):
            for op in donor_at.get(t, ()):
                for addr in regs[op[2]].values:
                    assert mem[addr + 3].const - mem[addr + 4].const == 8
                    found.add(addr)
            for reg in coeff_at.get(t, ()):
                assert all(regs[j].const == 2**32 - 8 for j in range(reg, reg + 8))

        build.base.prove(stock, header, observe=inspect)
        assert len(found) == 32

    neg = field(singles[0], 3).words
    assert all(field(r, 3).words == neg for r in singles)
    zero = tuple(vm.new_word(i) for i in range(8))
    for inst in vm.instructions.values():
        inst.tick += 1
    vm.add(0, "valu", ["vbroadcast", 0, 0], [zero], [(0,)])
    extra = defaultdict(list)
    retired = set()
    for lo in lows[:count]:
        hi = highs[lo]
        assert graph.slots[lo][0] == "multiply_add" and graph.uses[hi] == {lo}
        opcode = graph.slots[hi][0]
        anchor = graph.version(hi, graph.slots[hi][-1])
        load_refs = [anchor]
        if opcode == "vselect":
            alternate = graph.version(hi, graph.slots[hi][-2])
            load_refs.append(alternate)
            field(hi, 3).words = neg
        else:
            assert opcode == "multiply_add"
        field(hi, 4).words = zero
        anchors = []
        for lane in range(8):
            producers = []
            for r in load_refs:
                assert r in banks and graph.uses[r] == {hi}
                [(w, index)] = deps[r, lane]
                assert index == 0 and w in stores
                ptr = graph.slots[w][2]
                d = graph.source(ptr, w[0])
                assert d in donors
                producers.append((d, ptr - graph.slots[d][1]))
                if r == anchor:
                    anchors.append(field(w, 2).words[0])
                retired.add(w)
            assert producers[0][1] == 3
            if len(producers) == 2:
                assert producers[1] == (producers[0][0], 4)
        retired.update(load_refs)
        low = vm.instructions[key(lo)]
        out = field(lo, 1)
        orig = out.words
        out.words = tuple(vm.new_word(i) for i in range(8))
        extra[low.tick].extend(zip(orig, out.words, anchors, strict=True))
    removed_loads = banks & retired
    for (reader, lane), writers in deps.items():
        if reader not in removed_loads and masks[reader[0], graph.write[reader][0]] & (1 << lane):
            assert all(w not in retired for w, _ in writers)
    for ref in retired:
        del vm.instructions[key(ref)]
    # Allocate extra slots after each correction, before any existing consumer.
    captures = {}
    moved = []
    shift = 0
    for tick, slots in sorted(extra.items()):
        now = tick + shift
        n = (len(slots) + 11) // 12
        for inst in vm.instructions.values():
            if inst.tick > now:
                inst.tick += n
        for i, (result, delta, anchor) in enumerate(slots):
            read = vm.add(now + 1 + i // 12, "alu", ["+", 0, 0, 0], [(result,)], [(delta,), (anchor,)])
            captures.setdefault(anchor, []).append(vm.instructions[read])
        shift += n
    vm.mask_dead_reads()
    print("groups", count, "retired", Counter(r[1] for r in retired), "scratch pressure", vm.pressure(), flush=True)
    while True:
        conflicts = vm.resolve(1536, collect=True)
        if not conflicts:
            break
        repair = set()
        for err in conflicts:
            available = set(err.words) & captures.keys()
            if not available:
                print("unrepaired", err.words, err.chain[:4], flush=True)
                raise err
            repair.add(min(available))
        for anchor in sorted(repair):
            sites = captures.pop(anchor)
            # Capture immediately after the unique original VLOAD, before the
            # newly extended lifetime can collide with a tied vector neighbor.
            [birth] = [
                obj.tick
                for obj in vm.instructions.values()
                if any(op.write and anchor in op.words for op in obj.operands)
            ]
            word = vm.new_word(0)
            for obj in sites:
                build.operand(obj, 3).words = (word,)
            k = vm.add(birth + 1, "alu", ["+", 0, 0, 0], [(word,)], [(anchor,), (zero[0],)])
            moved.append(vm.instructions[k])
        print("conflicting captures paid", len(moved), flush=True)
    # Serialize overflow copies after their source's read phase and before
    # other writes in that tick. Other operations keep their relative order.
    base_times = {id(obj): obj.tick for obj in vm.instructions.values()}
    copy_ids = {id(obj) for obj in moved}
    overflow = defaultdict(list)
    occupancy = Counter(obj.tick for obj in vm.instructions.values() if id(obj) not in copy_ids and obj.engine == "alu")
    for obj in moved:
        if occupancy[obj.tick] >= 12:
            overflow[obj.tick].append(obj)
        occupancy[obj.tick] += 1
    delay = 0
    for tick, ops in sorted(overflow.items()):
        n = (len(ops) + 11) // 12
        for obj in vm.instructions.values():
            if base_times[id(obj)] >= tick:
                obj.tick += n
        for i, obj in enumerate(ops):
            obj.tick = tick + delay + i // 12
        delay += n
    horizon += delay
    layout = vm.resolve(1536)
    tape, _ = vm.lower(layout, horizon + shift + 1)
    return [bundle for bundle in tape if any(bundle.values())]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("migrate", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--groups", type=int, default=32, choices=range(1, 33))
    args = parser.parse_args()
    sys.path.insert(0, str(args.migrate.resolve()))
    tape = rewrite(importlib.import_module("migrate"), args.groups)
    replay(tape)
    with args.out.open("x") as out:
        json.dump(tape, out, separators=(",", ":"))
    print("issues", Counter(e for b in tape for e, ops in b.items() for _ in ops))
