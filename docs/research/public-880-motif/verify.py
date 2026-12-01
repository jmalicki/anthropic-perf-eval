"""Independently compare the frozen ISA results with the source and reference values."""

import argparse
import hashlib
import json
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from upstream.tests import frozen_problem as model


def run(kernel, memory):
    vm = model.Machine(memory, kernel, model.DebugInfo({}))
    vm.enable_debug = vm.enable_pause = False
    vm.run()
    return vm.cycle, vm.mem


def check(original, candidate, count):
    changes = Counter()
    for seed in range(count):
        random.seed(seed)
        tree = model.Tree.generate(10)
        inputs = model.Input.generate(tree, 256, 16)
        if seed >= count // 2:
            tree.values = [random.getrandbits(32) for _ in tree.values]
            inputs.values = [random.getrandbits(32) for _ in inputs.values]
        mem = model.build_mem_image(tree, inputs)
        x, baseline = run(original, mem)
        y, result = run(candidate, mem)
        assert (x, y) == (880, 879)
        addr = mem[6]
        assert (
            result[addr : addr + 256]
            == list(model.reference_kernel2(mem.copy()))[-1][addr : addr + 256]
        )
        changed = {i for i, (v, w) in enumerate(zip(baseline, result)) if v != w}
        assert changed <= {0}, (seed, changed)
        changes.update(changed)
    print("Seeds", count, "differing source memory words and counts", dict(changes))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--seeds", type=int, default=128)
    a = p.parse_args()
    src, dst = [
        json.loads(path.read_text())["instrs"] for path in (a.source, a.candidate)
    ]
    print(
        "Candidate compact SHA-256",
        hashlib.sha256(json.dumps(dst, separators=(",", ":")).encode()).hexdigest(),
    )
    check(src, dst, a.seeds)
