"""Replay standalone packet consumers with the local and frozen VLIW simulators."""

import argparse
import json
import random
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path

from problem import DebugInfo, Machine, SLOT_LIMITS
from upstream.problem import DebugInfo as FrozenDebugInfo
from upstream.problem import Machine as FrozenMachine

WIDTH = 8
ADDRESS, PARENT, CHILD, BIT, PARENT_MIX, CHILD_MIX = range(8, 56, 8)
PACKET = 64
HI, LO = 128, 136
STRIDE = 3
TABLE = 32
PARENT_OUT, CHILD_OUT = 112, 120


def placements(overlap):
    if overlap:
        # Two parity streams. Four 8-word loads whose bases are 2 apart occupy
        # 14 words per stream. They retain the two children at every even offset.
        return [PACKET + 14 * (lane % 2) + 2 * (lane // 2) for lane in range(WIDTH)]
    return [PACKET + WIDTH * lane for lane in range(WIDTH)]


def schedule(overlap, value_ready, bit_ready, delayed_root=False):
    bundles = []

    def put(cycle, engine, *op):
        while len(bundles) <= cycle:
            bundles.append({})
        slot = bundles[cycle].setdefault(engine, [])
        slot.append(op)
        assert len(slot) <= SLOT_LIMITS[engine]

    bases = placements(overlap)
    for lane, base in enumerate(bases):
        cycle = lane // 2
        put(cycle, "load", "vload", base, ADDRESS + lane)
        root_cycle = cycle + 1 + (delayed_root and lane == 0)
        put(root_cycle, "alu", "^", PARENT_MIX + lane, PARENT + lane, base + (2 if overlap else 0))

    if overlap:
        first_select = max(4, bit_ready)
        for parity in range(2):
            base = bases[parity]
            select_cycle = first_select + parity
            put(select_cycle, "flow", "vselect", base, BIT + parity, base + 1, base)
            for lane in range(parity, WIDTH, 2):
                mix_cycle = max(value_ready, select_cycle + 1)
                put(mix_cycle, "alu", "^", CHILD_MIX + lane, CHILD + lane, base + lane - parity)
        child_finished = max(value_ready, first_select + 2)
    else:
        # Same two descendant XOR packs and one vselect as pack-xor. A last
        # child-state dependency can leave both XOR arms ready simultaneously.
        end_arm = value_ready
        for lane, base in enumerate(bases):
            for arm, result in enumerate((LO, HI)):
                cycle = max(lane // 2 + 1, value_ready)
                while cycle < len(bundles) and len(bundles[cycle].get("alu", ())) == SLOT_LIMITS["alu"]:
                    cycle += 1
                put(cycle, "alu", "^", result + lane, CHILD + lane, base + arm + 1)
                end_arm = max(end_arm, cycle)
        child_finished = max(bit_ready, end_arm + 1)
        put(child_finished, "flow", "vselect", CHILD_MIX, BIT, HI, LO)

    store_cycle = max(5, child_finished + 1)
    put(store_cycle, "store", "vstore", 1, PARENT_MIX)
    put(store_cycle, "store", "vstore", 2, CHILD_MIX)
    return bundles


def run_sim(machine_cls, debug_cls, seed, overlap, value_ready, bit_ready, *, wrong_order=False, delayed_root=False):
    randomizer = random.Random(seed)
    memory = [randomizer.getrandbits(32) for _ in range(128)]
    records = [[randomizer.getrandbits(32) for _ in range(3)] for _ in range(16)]
    table = [
        word for root, lo, hi in records for word in ((lo, hi, root) if overlap and not wrong_order else (root, lo, hi))
    ]
    memory[TABLE : TABLE + len(table)] = table
    parents = [randomizer.randrange(len(records)) for _ in range(WIDTH)]
    parent_values = [randomizer.getrandbits(32) for _ in range(WIDTH)]
    child_values = [randomizer.getrandbits(32) for _ in range(WIDTH)]
    bits = [value & 1 for value in child_values]
    expected = memory.copy()
    for lane, parent in enumerate(parents):
        root, lo, hi = records[parent]
        expected[PARENT_OUT + lane] = parent_values[lane] ^ root
        expected[CHILD_OUT + lane] = child_values[lane] ^ (hi if bits[lane] else lo)
    bundles = schedule(overlap, value_ready, bit_ready, delayed_root)
    machine = machine_cls(memory, bundles, debug_cls({}))
    scratch = machine.cores[0].scratch
    scratch[1], scratch[2] = PARENT_OUT, CHILD_OUT
    scratch[ADDRESS : ADDRESS + WIDTH] = [TABLE + parent * STRIDE for parent in parents]
    scratch[PARENT : PARENT + WIDTH] = parent_values
    scratch[CHILD : CHILD + WIDTH] = child_values
    scratch[BIT : BIT + WIDTH] = bits
    machine.run()
    return machine.mem == expected, machine.cycle, bundles


def audit_schedule(path):
    """Test whether the saved schedule can keep all existing non-root issue times."""
    graph = json.loads(path.read_text())
    defs = {int(op["dest"][1:].split("_")[0]): op for op in graph["ssa_ops"] if op.get("dest")}
    by_id = {op["id"]: op for op in graph["ssa_ops"]}
    lanes = {int(key): value for key, value in graph["vector_group_lanes"].items()}
    issue = Counter(op["cycle"] for op in graph["ops"] if op["engine"] == "alu")

    def key(op):
        region = op.get("region") or {}
        return region.get("round"), region.get("group")

    def sources(op):
        return {src["VReg"]["id"] for src in op["srcs"]}

    by_region = defaultdict(list)
    for op in graph["ssa_ops"]:
        by_region[key(op)].append(op)
    summary = defaultdict(Counter)
    retiming_groups = defaultdict(list)
    for op in graph["ssa_ops"]:
        round_, group = key(op)
        region = op.get("region") or {}
        if op["opcode"] != "select_choice" or region.get("kind") != "node_xor" or round_ not in (4, 15):
            continue
        _, hi, lo = [src["VReg"]["id"] for src in op["srcs"]]
        counts = summary[round_]
        counts["sites"] += 1
        previous = by_region[round_ - 1, group]
        loads = [load for load in previous if load["opcode"] == "vload"]
        parent_xors = [xor for xor in previous if xor["opcode"] == "^" and xor["engine"] == "alu"]

        times = []
        for hi_lane, lo_lane in zip(lanes[hi], lanes[lo], strict=True):
            high, low = sources(defs[hi_lane]), sources(defs[lo_lane])
            (common,) = high & low
            arms = (high | low) - {common}
            assert len(arms) == 2
            (load,) = [load for load in loads if arms <= set(lanes[int(load["dest"][1:].split("_")[0])])]
            root, child0, child1, *_ = lanes[int(load["dest"][1:].split("_")[0])]
            assert arms == {child0, child1}
            (xor,) = [xor for xor in parent_xors if root in sources(xor)]
            earliest = 1 + max(by_id[dep]["cycle"] for dep in xor["dep_ids"])
            times.append((load["cycle"], xor["cycle"], earliest))

        pairs = [pair for parity in range(2) for pair in pairwise(times[parity::2])]
        if any(prev[0] >= next_[0] for prev, next_ in pairs):
            continue
        counts["ordered_loads"] += 1
        counts["root_WAR_as_scheduled"] += int(all(prev[1] <= next_[0] for prev, next_ in pairs))
        deadlines = sorted((next_[0], prev[2]) for prev, next_ in pairs)
        counts["root_WAR_without_slot_limits"] += int(all(first <= last for last, first in deadlines))
        slots = issue.copy()
        # Give retiming the benefit of all old root slots, and do not charge
        # the final two roots or any of the new child instructions.
        for _, old_cycle, _ in times:
            slots[old_cycle] -= 1
        for last, first in deadlines:
            free = next((c for c in range(first, last + 1) if slots[c] < SLOT_LIMITS["alu"]), None)
            if free is None:
                break
            slots[free] += 1
        else:
            counts["root_WAR_with_free_ALU_slots"] += 1
            retiming_groups[round_].append(group)
    for round_, counts in sorted(summary.items()):
        print("round", round_, dict(counts), "local ALU retiming sites", counts["root_WAR_with_free_ALU_slots"])
        if retiming_groups[round_]:
            print("  candidate groups", sorted(retiming_groups[round_]))


def replay():
    for machine_cls, debug_cls in [(Machine, DebugInfo), (FrozenMachine, FrozenDebugInfo)]:
        for value_ready, bit_ready in [(4, 4), (7, 7), (7, 4)]:
            for overlap in (False, True):
                for seed in range(128):
                    ok, cycles, bundles = run_sim(machine_cls, debug_cls, seed, overlap, value_ready, bit_ready)
                    assert ok, (machine_cls, value_ready, bit_ready, overlap, seed)
                counts = Counter()
                for bundle in bundles:
                    counts.update({engine: len(ops) for engine, ops in bundle.items()})
                print(
                    machine_cls.__module__,
                    value_ready,
                    bit_ready,
                    "overlap" if overlap else "pack-xor",
                    "cycles",
                    cycles,
                    "bundles",
                    len(bundles),
                    "slots",
                    dict(counts),
                    "packet scratch span",
                    max(placements(overlap)) - PACKET + WIDTH,
                )
        for mutation in ("wrong_order", "delayed_root"):
            correct, _, _ = run_sim(machine_cls, debug_cls, 0, True, 4, 4, **{mutation: True})
            assert not correct, (machine_cls, mutation)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule", type=Path, help="also audit a compatible packet-plan scheduler JSON")
    args = parser.parse_args()
    replay()
    if args.schedule:
        audit_schedule(args.schedule)
