"""Trace the two middle affine arms on the frozen benchmark."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random

from scripts.public_hash_trace import key, signatures
from upstream.tests import frozen_problem as frozen


def trace(kernel, seed):
    random.seed(seed)
    tree = frozen.Tree.generate(10)
    inputs = frozen.Input.generate(tree, 256, 16)
    ref, _ = signatures(tree, inputs)
    observed, views = set(), Counter()
    labels = {"merged FMA 33": 33, "merged FMA 16896": 16896}

    class Trace(frozen.Machine):
        def valu(self, core, *slot):
            if slot[0] == "multiply_add":
                _, _, x, y, b = slot
                pattern, bases = [], set()
                for lane in range(frozen.VLEN):
                    a, m, add = (core.scratch[v + lane] for v in (x, y, b))
                    for label, rnd, item in ref.get(key("multiply_add", a, m, add), ()):
                        if label in labels:
                            assert (label, rnd, item) not in observed
                            observed.add((label, rnd, item))
                            multiplier = labels[label]
                            assert (a == multiplier) != (m == multiplier)
                            pattern.append(multiplier)
                            bases.add(x if a == multiplier else y)
                if pattern:
                    assert len(pattern) == frozen.VLEN and len(bases) == 1
                    views[tuple(pattern), bases.pop(), b] += 1
            return super().valu(core, *slot)

    mem = frozen.build_mem_image(tree, inputs)
    expected = list(frozen.reference_kernel2(mem.copy()))[-1]
    sim = Trace(mem, kernel["instrs"], frozen.DebugInfo({}))
    sim.enable_pause = False
    sim.run()
    start = mem[6]
    assert sim.mem[start : start + 256] == expected[start : start + 256]
    assert len(observed) == 2 * 16 * 256
    return {
        "seed": seed,
        "cycles": sim.cycle,
        "matched_arms": len(observed),
        "views": [
            {"multipliers": p, "multiplier_base": m, "bias_base": b, "slots": n}
            for (p, m, b), n in sorted(views.items())
        ],
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument("--seeds", type=int, nargs="+", default=[123, 9241])
    args = ap.parse_args()
    data = json.loads(args.kernel.read_text())
    print(json.dumps([trace(data, seed) for seed in args.seeds], indent=2))
