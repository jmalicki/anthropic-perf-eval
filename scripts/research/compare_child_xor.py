"""Match selected and sibling child XOR operands on three frozen kernels."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

from upstream.tests import frozen_problem as f

C5 = 0xB55A4F09
ROUNDS = (4, 6, 15)


def signatures(tree, inputs):
    result = defaultdict(list)
    for lane, value in enumerate(inputs.values):
        node = 0
        for r in range(16):
            word = tree.values[node]
            if r in ROUNDS:
                sibling = node + 1 if node % 2 else node - 1
                for role, operand in (("selected", word), ("sibling", tree.values[sibling])):
                    result[tuple(sorted((value ^ C5, operand ^ C5)))].append((r, lane, role))
            value = f.myhash(value ^ word)
            node = 2 * node + 1 + (value & 1)
            if node >= len(tree.values):
                node = 0
    return result


class Trace(f.Machine):
    def step(self, bundle, core):
        for engine in ("alu", "valu"):
            for slot in bundle.get(engine, ()):
                if slot[0] != "^":
                    continue
                for lane in range(f.VLEN if engine == "valu" else 1):
                    self.xor_lanes += 1
                    key = tuple(sorted((core.scratch[slot[2] + lane], core.scratch[slot[3] + lane])))
                    for cell in self.patterns.get(key, ()):
                        self.hits[cell] += 1
                        self.locations[cell].append((core.pc - 1, engine, tuple(slot)))
        super().step(bundle, core)


def trace(path, seed, native_schedule=None):
    random.seed(seed)
    tree = f.Tree.generate(10)
    inputs = f.Input.generate(tree, 256, 16)
    memory = f.build_mem_image(tree, inputs)
    machine = Trace(memory, json.loads(path.read_text())["instrs"], f.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.patterns = signatures(tree, inputs)
    machine.hits = Counter()
    machine.locations = defaultdict(list)
    machine.xor_lanes = 0
    machine.run()
    expected = list(f.reference_kernel2(memory.copy()))[-1]
    assert machine.mem[memory[6] : memory[6] + 256] == expected[memory[6] : memory[6] + 256]
    ambiguous_signatures = sum(len(cells) > 1 for cells in machine.patterns.values())
    hist = Counter(
        (r, role, machine.hits[(r, lane, role)])
        for r in ROUNDS
        for lane in range(256)
        for role in ("selected", "sibling")
    )
    join = None
    if native_schedule is not None:
        from solver.count_bounds.child_arm_layouts import discover

        schedule = json.loads(native_schedule.read_text())
        arms = {op for site in discover(schedule) for op in site.arm_ops}
        sources = {
            (row["cycle"], row["engine"], tuple([row["opcode"], *map(int, row["slot"][1:])])): row["id"]
            for row in schedule["ops"]
        }
        calendar = {
            (cycle, engine, tuple(slot))
            for cycle, bundle in enumerate(machine.program)
            for engine, slots in bundle.items()
            for slot in slots
        }
        if len(sources) != len(schedule["ops"]) or len(calendar) != len(schedule["ops"]) or set(sources) != calendar:
            raise ValueError("kernel and scheduler calendar do not match")
        matched = {sources[location] for locations in machine.locations.values() for location in locations}
        join = {
            "structural_arm_ops": len(arms),
            "matched_in_arms": len(matched & arms),
            "matched_outside_arms": len(matched - arms),
            "arms_not_matched": len(arms - matched),
        }
    return {
        "cycles": machine.cycle,
        "xor_lanes": machine.xor_lanes,
        "native_arm_join": join,
        "ambiguous_signature_keys": ambiguous_signatures,
        "matches": [
            {"round": r, "role": role, "occurrences": n, "lanes": count} for (r, role, n), count in sorted(hist.items())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("public_864", type=Path)
    parser.add_argument("public_861", type=Path)
    parser.add_argument("--native-ssa", type=Path, help="also join to the #184 native child-arm matcher")
    args = parser.parse_args()
    print(
        json.dumps(
            {
                seed: {
                    name: trace(path, seed, args.native_ssa if name == "native" else None)
                    for name, path in (("native", args.native), ("864", args.public_864), ("861", args.public_861))
                }
                for seed in (123, 9241)
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
