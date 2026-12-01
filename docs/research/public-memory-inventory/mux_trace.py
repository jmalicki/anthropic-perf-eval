"""Trace destination variation and the last writer for each lane of one vector reload."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from upstream.tests import frozen_problem as model


class MemoryTrace(model.Machine):
    def step(self, bundle, core):
        events = []
        scratch = core.scratch
        for slot in bundle.get("load", ()):
            if slot[0] != "const":
                pointer = slot[2] + (slot[3] if slot[0] == "load_offset" else 0)
                events.append(
                    (
                        "load",
                        8 if slot[0] == "vload" else 1,
                        scratch[pointer],
                        tuple(slot),
                    )
                )
        for slot in bundle.get("store", ()):
            events.append(
                (
                    "store",
                    8 if slot[0] == "vstore" else 1,
                    scratch[slot[1]],
                    tuple(slot),
                )
            )
        if bundle:
            self.events.append((core.pc - 1, events))
        super().step(bundle, core)


def trace(kernel, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inputs)
    start = mem[6]
    machine = MemoryTrace(mem, kernel, model.DebugInfo({}))
    machine.events = []
    machine.enable_debug = machine.enable_pause = False
    machine.run()
    expected = list(model.reference_kernel2(mem))[-1]
    assert machine.mem[start : start + 256] == expected[start : start + 256]
    return machine.events


def observe(kernel, seeds, read_pc, read_dest):
    locations = defaultdict(set)
    writers = defaultdict(set)
    for seed in range(seeds):
        memory = {}
        for tick, (pc, events) in enumerate(trace(kernel, seed)):
            ordinal = 0
            for engine, width, base, slot in events:
                if engine == "load":
                    if pc == read_pc and slot[:2] == ("vload", read_dest):
                        for lane in range(width):
                            if base + lane in memory:
                                writers[lane].add(memory[base + lane])
                else:
                    locations[tick, ordinal, slot[0]].add(base)
                    ordinal += 1
                    for lane in range(width):
                        memory[base + lane] = (pc, slot, base, lane)
    varying = Counter((key[2], len(bases)) for key, bases in locations.items())
    print(
        "Store issues by opcode and observed destination count", sorted(varying.items())
    )
    for lane, observations in sorted(writers.items()):
        print("Reload lane", lane, sorted(observations))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--seeds", type=int, default=24)
    parser.add_argument("--read-pc", type=int, default=91)
    parser.add_argument("--read-dest", type=int, default=85)
    args = parser.parse_args()
    observe(
        json.loads(args.kernel.read_text())["instrs"],
        args.seeds,
        args.read_pc,
        args.read_dest,
    )
