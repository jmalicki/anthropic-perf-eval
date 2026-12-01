"""Match selected child XOR operands in native and public 864 frozen executions."""
import argparse
from collections import Counter
import json
from pathlib import Path
import random

from scripts.research.trace_public_child_groups import SelectTrace, child_operands
from upstream.tests import frozen_problem as f


class CountXor:
    def step(self, bundle, core):
        for engine in ('alu', 'valu'):
            self.xor_lanes += sum((1 if engine == 'alu' else f.VLEN) for slot in bundle.get(engine, ())
                                  if slot[0] == '^')
        super().step(bundle, core)


class PublicTrace(CountXor, SelectTrace):
    pass


class NativeTrace(CountXor, f.Machine):
    def step(self, bundle, core):
        for engine, slots in bundle.items():
            for slot in slots:
                if engine in ('alu', 'valu') and slot[0] == '^':
                    for lane in range(f.VLEN if engine == 'valu' else 1):
                        key = tuple(sorted((core.scratch[slot[2] + lane], core.scratch[slot[3] + lane])))
                        cell = self.operands.get(key)
                        if cell is not None:
                            self.cells[cell] += 1
        super().step(bundle, core)


def trace(path, seed, public=False):
    random.seed(seed)
    tree = f.Tree.generate(10)
    inputs = f.Input.generate(tree, 256, 16)
    memory = f.build_mem_image(tree, inputs)
    tape = json.loads(path.read_text())['instrs']
    machine = (PublicTrace if public else NativeTrace)(memory, tape, f.DebugInfo({}))
    machine.xor_lanes = 0
    machine.enable_pause = machine.enable_debug = False
    machine.operands = child_operands(tree, inputs)
    if public:
        machine.selects, machine.cells = {}, {}
    else:
        machine.cells = Counter()
    machine.run()
    expected = list(f.reference_kernel2(memory.copy()))[-1]
    assert machine.mem[memory[6]:memory[6] + 256] == expected[memory[6]:memory[6] + 256]
    counts = {}
    for r in (4, 6, 8, 15):
        matches = [machine.cells.get((r, g, lane)) for g in range(32) for lane in range(8)]
        counts[r] = sum(value is not None and (public or value == 1) for value in matches)
        if not public and any(value is not None and value != 1 for value in matches):
            raise ValueError('ambiguous operand match')
    return {'cycles': machine.cycle, 'xor_lanes': machine.xor_lanes, 'selected_child_xor_lanes': counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('native', type=Path)
    parser.add_argument('public_864', type=Path)
    args = parser.parse_args()
    print(json.dumps({seed: {'native': trace(args.native, seed),
                             'public_864': trace(args.public_864, seed, public=True)}
                      for seed in (123, 9241)}, indent=2))


if __name__ == '__main__':
    main()
