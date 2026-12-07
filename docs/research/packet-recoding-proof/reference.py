"""Apply the same arithmetic accounting to one executed path of the pinned reference."""

import argparse
import json
import random
from collections import Counter
from hashlib import sha256
from pathlib import Path

from semantic_floor import floor

from upstream.tests import frozen_problem as fp

SOURCE_SHA = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"


class Trace(fp.Machine):
    def step(self, instr, core):
        bundle = dict(instr)
        if "flow" in bundle:
            kept = []
            for slot in bundle["flow"]:
                if slot[0] in ("jump", "jump_indirect"):
                    self.transfers[slot[0]] += 1
                else:
                    kept.append(slot)
            bundle["flow"] = kept
        self.path.append(bundle)
        super().step(instr, core)


def compare(program, seed, target):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    memory = fp.build_mem_image(tree, inputs)
    machine = Trace(memory, program, fp.DebugInfo({}))
    machine.path = []
    machine.transfers = Counter()
    machine.run()
    fp.reference_kernel(tree, inputs)
    start = memory[6]
    if machine.cycle != 861 or machine.mem[start : start + 256] != inputs.values:
        raise ValueError("reference replay differs from its published result")
    return floor(machine.path, target) | {
        "seed": seed,
        "free_control": dict(machine.transfers),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    program = json.loads(args.reference.read_bytes())["instrs"]
    if sha256(json.dumps(program, separators=(",", ":")).encode()).hexdigest() != SOURCE_SHA:
        raise ValueError("unexpected reference program")
    print(
        json.dumps(
            {
                "source_sha256": SOURCE_SHA,
                "paths": [compare(program, seed, 860) for seed in (123, 9241)],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
