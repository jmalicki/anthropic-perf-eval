"""Distinguish demanded lanes from physical overfetch in the public deep cut."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path

from scripts.research.cut_frame_effects import (
    SECTIONS,
    live_memory_words,
    replay,
    scratch_effects,
    site_sets,
    version_lifetimes,
)
from scripts.research.deep_cut_restore import plan_restore
from scripts.research.frame_provenance import commit, entry_state
from scripts.research.public_861_frame_effects import analyze, get_products
from scripts.research.cut_frame_effects import validate_ownership
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.ssa_slot_cut import backward_reach
from scripts.research.two_region_dispatch import public_run, variants
from scripts.research.whole_tape_ownership import EXTERIOR, deep_entry, donor_demand, observe, read


def scratch_holes(code, pcs, tick, size):
    """Actual donor scratch availability before a bundle, without retiming."""
    live = set()
    for t, pc in reversed(tuple(pcs.items())):
        if t < tick:
            break
        reads, writes = set(), set()
        for engine, slots in code[pc].items():
            for slot in slots:
                outputs, inputs = scratch_effects(engine, slot)
                writes.update(word for base, width in outputs for word in range(base, base + width))
                reads.update(word for base, width in inputs for word in range(base, base + width))
        live = (live - writes) | reads
    free = set(range(size)) - live
    aligned_vectors = sum(set(range(base, base + 8)) <= free for base in range(0, size, 8))
    return {"live_words": len(live), "holes": len(free), "aligned_eight_word_holes": aligned_vectors}


def inspect_path(code, receipt, seed, choices, reads, sections, events, plan):
    donor = observe(code, 861, seed)
    capture = donor.capture
    physical_marginal, physical_deep = site_sets(receipt, seed, sections)
    ownership = {}
    public_run(code, seed, choices, reads, ownership=ownership)
    if physical_deep != ownership["deep"]:
        raise ValueError("deep word and site receipts disagree")
    marginal, _ = donor_demand(donor, sections, deep_entry(donor, physical_deep))
    semantic = ownership["deep_nodes"] | ownership["late_nodes"] | marginal
    selected = physical_marginal | physical_deep
    indices = capture["memory"][5]
    dirty = {
        address
        for node, (address, _, _) in capture["stores"].items()
        if node[:3] in physical_deep and address < indices
    }
    readers = defaultdict(set)
    semantic_readers = defaultdict(set)
    lanes = Counter()
    for node, (address, _, _, _, writer, _) in capture["load_address"].items():
        if node[:3] not in selected:
            continue
        readers[address].add(node[0])
        if node in semantic:
            semantic_readers[address].add(node[0])
        if writer is not None and writer[:3] in physical_deep and address < indices:
            lanes[node in semantic] += 1
    last_write = {
        address: node[0]
        for node, (address, _, _) in capture["stores"].items()
        if node[:3] in physical_deep and address in dirty
    }
    last_physical = {addr: max(last_write[addr] + 1, max(readers[addr], default=-1)) for addr in dirty}
    last_semantic = {addr: max(last_write[addr] + 1, max(semantic_readers[addr], default=-1)) for addr in dirty}
    peak = live_memory_words(capture, selected, demand=semantic)
    scratch, memory = entry_state()
    for event in events[: peak["prebundle_tick"]]:
        commit(event, scratch, memory)
    roles = Counter()
    for (region, node, start), end in version_lifetimes(capture, selected, demand=semantic).items():
        if region == "protected" and start <= peak["prebundle_tick"] <= end:
            address = capture["stores"][node][0]
            value = memory[address]
            role = (
                "constant"
                if value.const is not None
                else "unknown"
                if value.origin is None
                else "raw original"
                if value.mask == 0
                else "XOR-coded original"
            )
            roles[role] += 1
    restore = None
    if plan:
        if not set(plan.restored) <= dirty:
            raise ValueError("partial provider leaves the selected paid deep destination set")
        ancestry, _ = backward_reach(capture["parents"], plan.roots.values())
        unpaid = {node[:3] for node in ancestry} - selected
        unpaid_by_root = {}
        for word, root in plan.roots.items():
            root_ancestry, _ = backward_reach(capture["parents"], [root])
            missing = {node[:3] for node in root_ancestry} - selected
            if missing:
                unpaid_by_root[word] = sorted(missing)
        restore = {
            "source_ancestry_unpaid": sorted(unpaid),
            "unpaid_by_restore_root": unpaid_by_root,
            "replay": [
                replay(code, plan.code, capture, seed, 3, perturb=perturb, restored=plan.restored)
                for perturb in (False, True)
            ],
            "source_ancestry_paid": len({node[:3] for node in ancestry} & selected),
        }
    return {
        "physical": live_memory_words(capture, selected),
        "observed_semantic": peak,
        "peak_protected_roles": roles,
        "peak_donor_scratch": scratch_holes(code, capture["pcs"], peak["prebundle_tick"], len(scratch)),
        "semantic_disposable_capacity_shortfall": max(0, peak["peak"] - 512),
        "partial_restore": restore,
        "protected_deep_load_lanes": {"demanded": lanes[True], "overfetch": lanes[False]},
        "restore_safe_through_tick": [
            {
                "tick": tick,
                "physical": sum(t <= tick for t in last_physical.values()),
                "observed_semantic": sum(t <= tick for t in last_semantic.values()),
            }
            for tick in (116, 200, 300, 400, 500, 600, 707, 754, 827)
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("ownership", type=Path)
    parser.add_argument("--all-six", action="store_true")
    parser.add_argument("--partial-restore", action="store_true")
    args = parser.parse_args()
    sections = set(EXTERIOR) if args.all_six else SECTIONS
    code, digest = read(args.public, PINS[861])
    with gzip.open(args.ownership, "rt") as stream:
        receipt = json.load(stream)
    validate_ownership(receipt, digest)
    choices = variants(code)
    reads = {
        pc: {addr + lane for regs in slots.values() for addr in regs for lane in range(8)}
        for pc, slots in choices.items()
    }
    certified_code, layers = get_products(args.public)
    events, _, _ = analyze(certified_code, layers)
    plan = plan_restore(code, events, 2054) if args.partial_restore else None
    paths = {
        seed: inspect_path(code, receipt, seed, choices, reads, sections, events, plan) for seed in receipt["seeds"]
    }
    print(
        json.dumps(
            {
                "public_sha256": digest,
                "sections": sorted(sections),
                "restore": None if plan is None else plan.receipt,
                "paths": paths,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
