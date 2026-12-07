"""Keep packed inputs directly aligned by pinning later copies of their live-outs."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from extract import require
from scripts.research.frozen_region import straight_line_slot_effects


def launch_cut(plan, selected, alu_capacity):
    """Find a suffix with too little ALU service for literal boundary copies."""
    earliest = Counter(plan.ready(v) for v in selected)
    available = [alu_capacity - plan.claimed[tick]["alu"] for tick in range(plan.end)]
    demand = capacity = 0
    strongest = (0, plan.end, 0, 0)
    for tick in reversed(range(plan.end)):
        demand += earliest[tick]
        capacity += available[tick]
        strongest = max(strongest, (demand - capacity, tick, demand, capacity))
    deficit, tick, demand, capacity = strongest
    return {"suffix": [tick, plan.end], "copies": demand, "remaining_alu_slots": capacity, "deficit": deficit}


def split_liveouts(plan, pins, selected, zero):
    """Use one ordinary scratch copy per selected output and pin its new version.

    The provider keeps reading its original reaching versions. Placing and
    replaying the augmented graph checks all earlier reads and final pins.
    """
    patched = dict(pins)
    copies = []
    for version in sorted(selected, key=lambda v: (plan.ready(v), v)):
        ready = max(plan.ready(version), plan.ready(zero))
        tick = plan.reserve("alu", ready, plan.end - 1)
        result = plan.value(tick, 1)
        plan.issue(
            tick,
            "alu",
            ("+", 0, 0, 0),
            [(1, result, 0), (2, version, 0), (3, zero, 0)],
            reads=[(version, 1), (zero, 1)],
        )
        addr = patched.pop(version)
        patched[result] = addr
        copies.append([version, addr, tick, result])
    return patched, copies


def verify_boundary_versions(plan, physical, pinned, size):
    """Check every egress reaches the intended version in the emitted tape."""
    rows = defaultdict(list)
    for row in plan.claimed_slots():
        rows[row[0], row[1]].append(row)
    last = list(range(size))
    for tick, bundle in enumerate(physical):
        for engine, actual in bundle.items():
            for original, op in zip(rows[tick, engine], actual, strict=True):
                writes, _ = straight_line_slot_effects(engine, op)
                for (base, width), versions in zip(writes, plan.members[id(original)][: len(writes)], strict=True):
                    require(width == len(versions), "emitted live-out definition footprint changed")
                    last[base : base + width] = versions
    require(all(last[addr] == version for version, addr in pinned.items()), "final physical boundary identity changed")


def run(tape, pack):
    prefix = tape[: pack.DEADLINE]
    layout = pack.ScratchLayout(tape, pack.isa.SCRATCH_SIZE)
    pins = {v: layout.words[v] for v in layout.offsets if layout.born[v] < 2 * pack.DEADLINE <= layout.last_read[v]}
    full = pack.Placement(tape, layout, list(range(len(tape))), len(tape))
    suffix_cuts = {}
    plans = {}
    for early in (False, True):
        plan, _, _ = pack.setup(prefix, copies=(), early=early)
        selected = {v for row in plan.inserted if row[1] == "store" for v in plan.members[id(row)][1] if v in pins}
        require(len(pins) == 1136 and len(selected) == 16, "source boundary changed")
        plans[early] = plan, selected
        suffix_cuts["early_formulas" if early else "original_formulas"] = launch_cut(
            plan, selected, pack.isa.SLOT_LIMITS["alu"]
        )

    plan, selected = plans[True]
    patched, copies = split_liveouts(plan, pins, selected, zero=0)
    physical, peak = pack.place_affinities(plan, patched)
    verify_boundary_versions(plan, physical, patched, pack.isa.SCRATCH_SIZE)
    checked = pack.check_live_prefix_reads(prefix, physical, plan, full.old, full.original_members)
    pack.frame_demo(prefix, physical, pins.values())
    return physical, {
        "source_sha256": pack.PIN,
        "ordered_tape_sha256": sha256(json.dumps(physical, separators=(",", ":")).encode()).hexdigest(),
        "cycles": len(physical),
        "issue_counts": dict(Counter(engine for row in physical for engine in row for _ in row[engine])),
        "copies": copies,
        "peak_live_scratch_words": peak,
        "old_reads_in_changed_table": checked,
        "preserved_native_liveouts": len(pins),
        "physical_replays": 4,
        "reaching_boundary_versions_checked": len(patched),
        "release_port_cuts": suffix_cuts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--emit", type=Path)
    args = parser.parse_args()
    import pack

    tape = json.loads(args.input.read_text())
    require(sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest() == pack.PIN, "wrong source tape")
    physical, report = run(tape, pack)
    if args.emit:
        with args.emit.open("x") as stream:
            stream.write(json.dumps(physical, separators=(",", ":")) + "\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
