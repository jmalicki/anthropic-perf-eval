"""Classify direct child-select consumers on a frozen 864/865 tape.

Run with python -m scripts.research.trace_public_child_groups KERNEL.json.
Round and group indices are zero-based. Counts refer to one frozen seed.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

from upstream.tests import frozen_problem as f


def child_operands(tree, inp):
    operands = {}
    for i, value in enumerate(inp.values):
        node = 0
        for r in range(16):
            word = tree.values[node]
            if r in (4, 6, 8, 15):
                key = tuple(sorted((value ^ 0xB55A4F09, word ^ 0xB55A4F09)))
                assert key not in operands, "ambiguous reference operand pair on this seed"
                operands[key] = (r, i // f.VLEN, i % f.VLEN)
            value = f.myhash(value ^ word)
            node = 2 * node + 1 + (value & 1)
            if node >= len(tree.values):
                node = 0
    return operands


class ObservedScratch(list):
    """Record every simulator write, including writes of unchanged values."""

    def __init__(self, words):
        super().__init__(words)
        self.writes = []

    def __setitem__(self, addr, value):
        self.writes.append(addr)
        super().__setitem__(addr, value)


class SelectTrace(f.Machine):
    def step(self, bundle, core):
        if not isinstance(core.scratch, ObservedScratch):
            core.scratch = ObservedScratch(core.scratch)
        old = core.scratch
        old.writes.clear()
        selected = {}
        for engine, slots in bundle.items():
            for slot_index, slot in enumerate(slots):
                if slot[0] == "vselect":
                    for lane in range(f.VLEN):
                        selected[slot[1] + lane] = (core.pc - 1, slot_index)
                if engine in ("alu", "valu") and slot[0] == "^":
                    for lane in range(f.VLEN if engine == "valu" else 1):
                        a, b = slot[2] + lane, slot[3] + lane
                        key = tuple(sorted((old[a], old[b])))
                        cell = self.operands.get(key)
                        if cell is not None:
                            parents = [self.selects[x] for x in (a, b) if x in self.selects]
                            assert len(parents) == 1 and cell not in self.cells
                            self.cells[cell] = parents[0]
        super().step(bundle, core)
        for addr in old.writes:
            self.selects.pop(addr, None)
        self.selects.update(selected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    tape = json.loads(args.kernel.read_text())["instrs"]
    random.seed(args.seed)
    tree = f.Tree.generate(10)
    inp = f.Input.generate(tree, 256, 16)
    memory = f.build_mem_image(tree, inp)
    machine = SelectTrace(memory, tape, f.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.operands = child_operands(tree, inp)
    machine.selects, machine.cells = {}, {}
    machine.run()
    expected = list(f.reference_kernel2(memory.copy()))[-1]
    start = memory[6]
    assert machine.mem[start : start + 256] == expected[start : start + 256]
    assert len(machine.cells) == 1024
    print("cycles", machine.cycle)
    for r in (4, 6, 8, 15):
        groups = defaultdict(list)
        for g in range(32):
            sizes = Counter(machine.cells[r, g, lane] for lane in range(f.VLEN))
            groups[tuple(sorted(sizes.values()))].append(g)
        print("round", r, dict(groups))


if __name__ == "__main__":
    main()
