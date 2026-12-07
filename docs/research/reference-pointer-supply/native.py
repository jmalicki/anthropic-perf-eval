"""Check nearby pointer availability in actual native D5 packets on both layouts."""

from collections import Counter
import json
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "docs/research/dual16-anchor-supply")]
import problem
from upstream.tests import frozen_problem
from suppliers import audit, setup


def check(tape, abi, seed):
    _, groups = audit(tape, abi, seed)
    packets = {row[0] for group in groups.values() for row in group}
    assert len(packets) == 128
    rng = random.Random(seed)
    tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
    inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
    image = abi.build_mem_image(tree, inp)
    counts = Counter()
    rows = set()

    class Trace(abi.Machine):
        def step(self, instr, core):
            for k, slot in enumerate(instr.get("load", ())):
                if (self.cycle, "load", k) in packets:
                    a = core.scratch[slot[2]]
                    words = self.mem[a : a + 8]
                    rows.add(words[3])
                    for delta in (-4, 4):
                        for field in (3, 4):
                            counts[str((field, delta))] += int(words[field] + delta in words)
            super().step(instr, core)

    Trace(image, tape, abi.DebugInfo({})).run()
    return dict(packets=len(packets), distinct_rows=len(rows), neighbor_hits=dict(counts))


if __name__ == "__main__":
    source = setup.read_tape(ROOT / "docs/research/interleaved-pooled-retiming/dual16-887.json.gz", setup.DUAL16_SHA)
    print(
        json.dumps(
            dict(
                sha256=setup.DUAL16_SHA,
                samples={
                    abi.__name__: {s: check(source, abi, s) for s in (123, 9241)} for abi in (problem, frozen_problem)
                },
            ),
            indent=2,
            sort_keys=True,
        )
    )
