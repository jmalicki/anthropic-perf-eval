"""Compose the width-four producer, D7 readout and ordinary R9 arithmetic."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json
import random

import problem
from audit import read_source, readout_patch
from scripts.research import native_d3_d5_d7_four_stride as producer
from stride_four import variant
from upstream.tests import frozen_problem


def build(archive):
    tape, ssa = read_source(archive)
    code, report = producer.audit(archive)
    staged = producer.build(code, report)
    edits, remove, setup = variant(tape, ssa, True)
    for t, e, i, before, after in readout_patch(tape, ssa):
        if (t, e, i) in edits:
            raise ValueError("two consumer edits on one slot")
        edits[t, e, i] = [after[0], *(v - 74 if 1400 <= v < 1484 else v for v in after[1:])]
    for (t, e, i), new in edits.items():
        old = tape[t][e][i]
        if old != staged[t][e][i]:
            raise ValueError(f"producer overlap at tick {t} on {e}/{i}: {old} / {staged[t][e][i]}")
        staged[t][e][i] = new
    for t, e, i in sorted(remove, reverse=True):
        if tape[t][e][i] != staged[t][e][i]:
            raise ValueError("producer/deletion conflict")
        staged[t][e].pop(i)
    for t, slots in setup.items():
        staged[t]["alu"] += slots
    for i, bundle in enumerate(staged):
        for e, slots in bundle.items():
            if len(slots) > problem.SLOT_LIMITS[e]:
                raise ValueError(f"capacity violation {i} {e}")
    digest = sha256(json.dumps(staged, separators=(",", ":")).encode()).hexdigest()
    if digest != "3fa8ef6bee61d7e8bd8f219ec0edef5f0a2fd11d26fea48d61d4fa35ce600dbc":
        raise ValueError(f"unexpected fused instruction digest {digest}")
    return staged


def run(model, code, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inputs)
    final = list(model.reference_kernel2(mem.copy()))[-1]
    machine = model.Machine(mem, code, model.DebugInfo({}), n_cores=1)
    machine.enable_debug = False
    machine.enable_pause = False
    machine.run()
    slab = mem[5]
    if machine.mem[:slab] != mem[:slab] or machine.mem[slab + 256 :] != final[slab + 256 :]:
        bad = next(
            (i for i, v in enumerate(machine.mem) if i < slab and v != mem[i] or i >= slab + 256 and v != final[i]),
            None,
        )
        raise ValueError(f"wrong {model.__name__} seed {seed} output at {bad}")
    return {"layout": model.__name__, "seed": seed, "cycles": machine.cycle}


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    code = build(args.archive)
    print(
        json.dumps(
            {
                "tape_digest": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
                "engine_counts": {e: sum(len(b.get(e, [])) for b in code) for e in problem.SLOT_LIMITS},
            }
        ),
        flush=True,
    )
    for model in (problem, frozen_problem):
        for seed in (1, 67, 123, 9241):
            print(json.dumps(run(model, code, seed)), flush=True)
