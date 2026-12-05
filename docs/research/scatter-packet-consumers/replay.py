"""Replay the pinned zero-reread tape and its bundle-preserving compact schedule."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem
from compact import schedule
from frame import prove


def wire(code):
    return json.dumps(code, sort_keys=True, separators=(",", ":")).encode()


def run(model, code, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inp = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inp)
    gold = list(model.reference_kernel2(mem.copy()))[-1]
    m = model.Machine(mem, code, model.DebugInfo({}), n_cores=1)
    m.enable_pause = False
    m.enable_debug = False
    m.run()
    slab = mem[5]
    if m.mem[:slab] != mem[:slab] or m.mem[slab + 256 :] != gold[slab + 256 :]:
        bad = next(i for i, v in enumerate(m.mem) if i < slab and v != mem[i] or i >= slab + 256 and v != gold[i])
        raise ValueError(f"{model.__name__} seed {seed}: wrong {bad}")
    return [model.__name__, seed, m.cycle]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-compacted", type=Path)
    args = parser.parse_args()
    data = gzip.decompress(Path(__file__).with_name("tape.json.gz").read_bytes())
    if sha256(data).hexdigest() != "5d448e93f7f17d718306ad38642379f8426ec5a4e604f9843feb0c66ee7d0b88":
        raise ValueError("physical tape digest")
    source = json.loads(data)
    reduced = schedule(source)
    for code in (source, reduced):
        print(
            json.dumps(
                {
                    "cycles": len(code),
                    "sha256": sha256(wire(code)).hexdigest(),
                    "issues": {e: sum(len(b.get(e, ())) for b in code) for e in problem.SLOT_LIMITS},
                    "frames": [prove(code, n) for n in (7, 8)],
                    "machines": [run(m, code, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)],
                }
            ),
            flush=True,
        )
    if args.write_compacted:
        with args.write_compacted.open("xb") as stream:
            stream.write(gzip.compress(wire(reduced), mtime=0))


if __name__ == "__main__":
    main()
