"""Replay Kiet865's group-0 D5 packet and D6 child slice at original PCs."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.research.public_d5_d9_cone import PINS, closure, trace
from scripts.research.ssa_slot_cut import work
from upstream.tests import frozen_problem as frozen


def verify_child_window(instrs, seed):
    donor = {}
    trace(instrs, 865, seed, capture=donor, group_costs=True)
    heads = donor["heads"]
    roots = {next(iter(heads[rnd, item])) for rnd in (5, 6) for item in range(frozen.VLEN)}
    warm_nodes = donor["deep_warm_groups"][0]
    warm = closure(donor["parents"], roots, donor["deep_stops"] | (donor["parents"].keys() - warm_nodes))
    packet_loads = {token[:3] for token in warm if token[1] == "load"}
    if len(packet_loads) != frozen.VLEN:
        raise ValueError("group 0 no longer has exactly eight packet loads through D6")
    pointers = {donor["load_address"][token][1] for token in warm if token[:3] in packet_loads}
    retained = {
        token[:3]
        for token in closure(
            donor["parents"], roots, donor["deep_stops"] | pointers | (donor["parents"].keys() - warm_nodes)
        )
    }
    if work(retained) != {"alu": 24, "valu": 0, "load": 8, "store": 0, "flow": 2, "arith": 24}:
        raise ValueError("pinned group-0 physical issue shape changed")
    by_tick = defaultdict(list)
    reads = defaultdict(set)
    expected = defaultdict(dict)
    for tick, engine, issue in sorted(retained):
        slot = donor["slots"][tick, engine, issue]
        by_tick[tick].append((engine, slot))
        _, operands = slot_effects(engine, slot)
        reads[donor["pcs"][tick]].update(word for base, width in operands for word in range(base, base + width))
    for rnd in (5, 6):
        for item in range(frozen.VLEN):
            (token,) = heads[rnd, item]
            tick, engine, issue, lane = token
            [(base, _)], _ = slot_effects(engine, donor["slots"][token[:3]])
            refs = donor["reference"]
            expected[tick][base + lane] = refs[rnd, item, "val"] ^ refs[rnd, item, "node_val"]

    observed = {}
    trace(instrs, 865, seed, capture=observed, extra_reads=reads)
    # Every retained VLOAD issues all eight physical reads. Reconstruct the actual immutable
    # packet frame from initial words or reaching writes; reject conflicting epochs.
    memory = [0] * len(donor["memory"])
    packet_frame = {}
    for token, (address, _, opcode, _, stored, _) in donor["load_address"].items():
        if token[:3] not in packet_loads:
            continue
        if opcode != "vload":
            raise ValueError("expected full-width packet read")
        value = donor["memory"][address] if stored is None else donor["stores"][stored][2]
        if packet_frame.setdefault(address, value) != value:
            raise ValueError("packet address has multiple reaching epochs")
    for address, value in packet_frame.items():
        memory[address] = value

    machine = frozen.Machine(memory, [], frozen.DebugInfo({}))
    core = machine.cores[0]
    seeded = {}
    live_versions = set()
    for tick, slots in sorted(by_tick.items()):
        bundle = defaultdict(list)
        for word, (version, value) in observed["extra_versions"][tick].items():
            if version is not None and version[:3] in retained:
                if seeded.get(word) != version:
                    raise ValueError("retained producer does not reach its physical reader")
            else:
                live_versions.add((word, version))
                core.scratch[word] = value
                seeded[word] = version
        for engine, slot in slots:
            bundle[engine].append(slot)
        machine.step(bundle, core)
        for _, engine, issue in (key for key in retained if key[0] == tick):
            [(base, width)], _ = slot_effects(engine, donor["slots"][tick, engine, issue])
            for lane in range(width):
                seeded[base + lane] = tick, engine, issue, lane
        for word, value in expected[tick].items():
            if core.scratch[word] != value:
                raise ValueError("reduced packet mix differs from independent frozen traversal")
    if machine.mem != memory:
        raise ValueError("read-only child window changed memory")

    return {
        "seed": seed,
        "issues": work(retained),
        "packet_words": len(packet_frame),
        "live_scratch_versions": len(live_versions),
        "exported_mix_words": sum(map(len, expected.values())),
        "occupied_original_ticks": len(by_tick),
        "first_pc": donor["pcs"][min(by_tick)],
        "last_pc": donor["pcs"][max(by_tick)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 123, 9241])
    args = parser.parse_args()
    instrs = json.loads(args.kernel.read_bytes())["instrs"]
    if hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest() != PINS[865]:
        raise ValueError("wrong donor")
    print(json.dumps([verify_child_window(instrs, seed) for seed in args.seeds], indent=2))


if __name__ == "__main__":
    main()
