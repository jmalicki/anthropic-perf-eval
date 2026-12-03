"""Bind the R7 port screen to a verified physical retiming of the reserve tape."""

import argparse
from collections import Counter
import json
from pathlib import Path

from problem import VLEN
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_reuse_distance import trace

from probe import Site, identify_sites, run


def read(path):
    return json.loads(path.read_bytes())


def slots(tape):
    return (
        (tick, engine, i, tuple(slot))
        for tick, bundle in enumerate(tape)
        for engine, group in bundle.items()
        for i, slot in enumerate(group)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("original", "schedule", "shared", "guarded", "graph", "assignment", "retimed", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    original = read(args.original)["instrs"]
    ssa = read(args.schedule)
    shared = read(args.shared)["instrs"]
    guarded = read(args.guarded)["instrs"]
    retimed_tape = read(args.retimed)["instrs"]
    graph = read(args.graph)
    assignment = read(args.assignment)
    shared_slots, guarded_slots = list(slots(shared)), list(slots(guarded))
    if [(t, e, i, slot[0]) for t, e, i, slot in shared_slots] != [
        (t, e, i, slot[0]) for t, e, i, slot in guarded_slots
    ]:
        raise ValueError("guarded input changed issue placement or opcode")
    changed_id, change = assignment["changed_slot"]
    shifted = set(assignment["shifted"])
    times = assignment["times"]
    indices = graph["member"]
    expected = Counter()
    for i, (tick, engine, _, slot) in enumerate(guarded_slots):
        assert graph["cycle"][indices[i]] == tick
        if i == changed_id:
            engine, slot = change
        target_tick = times[indices[i]]
        if i in shifted:
            opcode, dest, left, right = slot
            for lane in range(VLEN):
                expected[target_tick, "alu", (opcode, dest + lane, left + lane, right + lane)] += 1
        else:
            expected[target_tick, engine, tuple(slot)] += 1
    expected.update((tick, engine, tuple(slot)) for tick, engine, slot in assignment["inputs"])
    if expected != Counter((t, e, slot) for t, e, _, slot in slots(retimed_tape)):
        raise ValueError("retimed tape and supplied assignment differ")

    ops, _, _, _, reads = trace(original)
    reads = iter(reads)
    versions = [tuple(next(reads) for _ in slot_effects(o.engine, o.slot)[1]) for o in ops]
    by_slot = {(o.tick, o.engine, tuple(o.slot)): i for i, o in enumerate(ops)}
    by_id = {o["id"]: o for o in ssa["ops"]}
    by_shared = {(t, e, slot): i for i, (t, e, _, slot) in enumerate(shared_slots)}

    def tick_at(original_index):
        if original_index < 0:
            raise ValueError("branch operand has no scheduled writer")
        op = ops[original_index]
        index = by_shared[op.tick, op.engine, tuple(op.slot)]
        if index == changed_id:
            raise ValueError("a port definition has a replacement encoding")
        return times[indices[index]]

    def ssa_id(op):
        physical = by_id[op["id"]]
        opcode, *operands = physical["slot"]
        return by_slot[physical["cycle"], physical["engine"], (opcode, *map(int, operands))]

    def bit_ready(op, arg):
        return max(tick_at(ref) for ref, _ in versions[op][arg]) + 1

    def group(round_, index):
        return [
            o
            for o in ssa["ssa_ops"]
            if o["source_info"].get("round") == round_
            and o["source_info"].get("group") == index
            and o["source_info"].get("phase") == "tree_access"
        ]

    sites = []
    for site in identify_sites(original, ssa):
        d5 = group(5, site.group)
        d7 = group(7, site.group)
        (tail,) = [ssa_id(o) for o in d7 if o["opcode"] == "multiply_add" and o["cycle"] == site.final_fma]
        (bias,) = [ssa_id(o) for o in d7 if o["opcode"] == "vselect"]
        packets = tuple(tick_at(ssa_id(o)) for o in d5 if o["opcode"] == "vload")
        gather = min(tick_at(ssa_id(o)) for o in d7 if o["opcode"] == "vload")
        sites.append(
            Site(site.group, packets, bit_ready(bias, 0), bit_ready(tail, 0), tick_at(bias), tick_at(tail), gather)
        )
    args.out.write_text(json.dumps(run(retimed_tape, sites, ablations=False), indent=2) + "\n")


if __name__ == "__main__":
    main()
