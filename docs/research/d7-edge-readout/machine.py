"""Exercise real eight-word LOADs against a separately packed 512-word slab."""

import json
import random
from argparse import ArgumentParser

from audit import analyze, read_source

import problem
from upstream.tests import frozen_problem


def compact(old):
    if len(old) != 512:
        raise ValueError("expected the two 256-word regions")
    new = [0] * 512
    for i in range(32):
        start = 24 + 3 * i
        new[4 * i : 4 * i + 3] = old[start : start + 3]
    for i in range(128):
        start = 120 + 3 * i
        left, right, root = old[start : start + 3]
        j = 128 + 3 * i
        new[j : j + 3] = root, left, right
    return new


def reduced(model):
    # Each old record and each surrounding lane has a distinct word.
    old = list(range(512))
    formed = compact(old)
    for i in range(128):
        addr = 123 + 3 * i
        if not (0 <= addr and addr + 8 <= 512):
            raise ValueError("verification failed: 0 <= addr and addr + 8 <= 512")
        program = [{"load": [["const", 0, addr]]}, {"load": [["vload", 1, 0]]}]
        machine = model.Machine(formed, program, model.DebugInfo({}), n_cores=1)
        machine.run()
        if not (machine.cores[0].scratch[6:9] == [122 + 3 * i, 120 + 3 * i, 121 + 3 * i]):
            raise ValueError(
                "verification failed: machine.cores[0].scratch[6:9] == [122 + 3 * i, 120 + 3 * i, 121 + 3 * i]"
            )


def four_record_bank(model):
    """Retimed four-record bank, including roots, alternating child lanes, and the final record."""
    table = compact(list(range(512)))
    records = [0, 31, 72, 127]
    for mask in range(16):
        program = []
        for item in reversed(range(4)):
            program.append({"load": [["vload", 10 + 2 * item, item]]})
            program.append({"alu": [["^", 48 + item, 15 + 2 * item, 40 + item]]})
        program.append({"flow": [["vselect", 64, 32, 16, 17]]})
        machine = model.Machine(table, program, model.DebugInfo({}), n_cores=1)
        scratch = machine.cores[0].scratch
        for item, record in enumerate(records):
            scratch[item] = 123 + 3 * record
            scratch[32 + 2 * item] = (mask >> item) & 1
            scratch[40 + item] = 0x7A5A0000 + item
        machine.run()
        for item, record in enumerate(records):
            if not (scratch[48 + item] == (122 + 3 * record) ^ (0x7A5A0000 + item)):
                raise ValueError("verification failed: scratch[48 + item] == 122 + 3 * record ^ 2052718592 + item")
            if not (scratch[64 + 2 * item] == 120 + 3 * record + (1 - ((mask >> item) & 1))):
                raise ValueError(
                    "verification failed: scratch[64 + 2 * item] == 120 + 3 * record + (1 - (mask >> item & 1))"
                )


def replay(model, tape, ssa, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inp = model.Input.generate(tree, 256, 16)
    image = model.build_mem_image(tree, inp)
    slab = image[5]
    patched, hooks = analyze(tape, ssa, {29, 30, 31}, details=True)
    machine = model.Machine(image, patched, model.DebugInfo({}), n_cores=1)
    machine.enable_pause = False
    machine.enable_debug = False
    ordinary_load = machine.load
    loads = 0

    def read(core, *slot):
        nonlocal loads
        if slot[0] != "vload" or (machine.cycle, slot[1]) not in hooks:
            return ordinary_load(core, *slot)
        _, dest, ptr = slot
        # Supply the compact memory and its corresponding pointer through this
        # interface. All other instructions, including all STOREs, use native memory.
        backing = machine.mem
        old = core.scratch[ptr]
        row, rem = divmod(old - slab - 120, 3)
        if not (rem == 0 and 0 <= row < 128):
            raise ValueError("verification failed: rem == 0 and 0 <= row < 128")
        machine.mem = compact(backing[slab : slab + 512])
        core.scratch[ptr] = old - slab + 3
        try:
            ordinary_load(core, "vload", dest, ptr)
        finally:
            core.scratch[ptr] = old
            machine.mem = backing
        loads += 1

    machine.load = read
    machine.run()
    gold = list(model.reference_kernel2(image))[-1]
    if not (machine.mem[:slab] == gold[:slab]):
        raise ValueError("verification failed: machine.mem[:slab] == gold[:slab]")
    if not (machine.mem[slab + 256 :] == gold[slab + 256 :]):
        raise ValueError("verification failed: machine.mem[slab + 256:] == gold[slab + 256:]")
    if not (loads == 256 and machine.cycle == 883):
        raise ValueError("verification failed: loads == 256 and machine.cycle == 883")
    return {
        "layout": model.__name__,
        "seed": seed,
        "cycles": machine.cycle,
        "loads": loads,
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("directory")
    args = p.parse_args()
    tape, ssa = read_source(args.directory)
    for model in (problem, frozen_problem):
        reduced(model)
        four_record_bank(model)
        for seed in (123, 9241):
            print(json.dumps(replay(model, tape, ssa, seed)))
