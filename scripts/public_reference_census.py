"""Census executed frozen-machine slots from captured kernel JSON."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random

from scripts.capture_public_kernel import check_bundles
from upstream.tests import frozen_problem as frozen


class CensusMachine(frozen.Machine):
    def __init__(self, *args):
        super().__init__(*args, n_cores=1)
        self.slots = Counter()
        self.words_written = Counter()
        self.pcs = []
        self.dispatches = []
        self.idle = []

    def step(self, instr, core):
        pc = core.pc - 1
        self.pcs.append(pc)
        if instr:
            self.idle.append(60 - len(instr.get("alu", ())) - 8 * len(instr.get("valu", ())))
        for engine, slots in instr.items():
            for slot in slots:
                op = slot[0]
                self.slots[engine, op] += 1
                if engine == "store":
                    start = core.scratch[slot[1]]
                    width = frozen.VLEN if op == "vstore" else 1
                    self.words_written.update(range(start, start + width))
        super().step(instr, core)
        if any(op[0] in ("jump", "jump_indirect") for op in instr.get("flow", ())):
            self.dispatches.append((pc, core.pc))


def census(path, seed):
    program = check_bundles(json.loads(path.read_text())["instrs"])
    random.seed(seed)
    tree = frozen.Tree.generate(10)
    inputs = frozen.Input.generate(tree, 256, 16)
    mem = frozen.build_mem_image(tree, inputs)
    machine = CensusMachine(mem, program, frozen.DebugInfo(scratch_map={}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    expected = list(frozen.reference_kernel2(mem.copy()))[-1]
    values_end = mem[6] + 256
    if machine.mem[mem[6] : values_end] != expected[mem[6] : values_end]:
        raise ValueError(f"frozen output mismatch at seed {seed}")
    counts = {
        engine: {op: count for (e, op), count in sorted(machine.slots.items()) if e == engine}
        for engine in frozen.SLOT_LIMITS
    }
    ranges = zip(("header", "tree", "index", "values"), (0, *mem[4:7]), (*mem[4:7], values_end))
    return {
        "kernel": str(path),
        "seed": seed,
        "cycles": machine.cycle,
        "address_space_packets": len(program),
        "nonempty_packets": sum(map(bool, program)),
        "visited_packets": len(machine.pcs),
        "distinct_pcs": len(set(machine.pcs)),
        "dispatches": machine.dispatches,
        "engine_slots": {engine: sum(ops.values()) for engine, ops in counts.items()},
        "opcode_slots": counts,
        "arithmetic_idle": {
            "first": machine.idle[0],
            "middle": sum(machine.idle[1:-3]),
            "last_three": machine.idle[-3:],
        },
        "word_writes": {region: sum(machine.words_written[i] for i in range(lo, hi)) for region, lo, hi in ranges},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernels", type=Path, nargs="+", help="captured kernel JSON files")
    args = parser.parse_args()
    print(json.dumps([census(path, seed) for path in args.kernels for seed in (123, 9241)], indent=2))


if __name__ == "__main__":
    main()
