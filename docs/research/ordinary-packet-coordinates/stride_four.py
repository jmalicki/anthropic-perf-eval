"""Price the actual R9/R10 lowering with a stride-four D7 input coordinate."""

import argparse
import json
import random
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

import problem
from upstream.tests import frozen_problem


def read(directory, name, digest):
    data = (directory / name).read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("unexpected original export")
    return json.loads(data)


def variant(tape, ssa, integration=False):
    defs = {o["dest"]: o for o in ssa["ssa_ops"]}
    phys = {o["id"]: o for o in ssa["ops"]}

    def operand(o, i):
        v = o["srcs"][i]["VReg"]
        return defs[f"v{v['id']}_{v['width'][0]}"]

    def slot(o):
        sl = phys[o["id"]]["slot"]
        return [sl[0], *map(int, sl[1:])]

    def key(o):
        t = o["cycle"]
        e = o["engine"]
        s = slot(o)
        return t, e, tape[t][e].index(s)

    groups = defaultdict(list)
    for o in ssa["ssa_ops"]:
        info = o["source_info"]
        if info["round"] == 9 and info["phase"] == "tree_access" and o["opcode"] in ("vselect", "multiply_add"):
            groups[info["group"]].append(o)
    edits = {}
    input_slots = set()
    deleted = set()
    for g, seq in groups.items():
        select, middle, final = seq
        if (
            [o["opcode"] for o in seq] != ["vselect", "multiply_add", "multiply_add"]
            or operand(middle, 2) != select
            or operand(final, 2) != middle
        ):
            raise ValueError(g)
        mult, minus = operand(middle, 1), operand(final, 1)
        for b, value, old in ((mult, -1537, 2863311532), (minus, -1535, -1)):
            const = operand(b, 0)
            if slot(const)[-1] != old:
                raise ValueError("unexpected coefficient")
            edits[key(const)] = ["const", slot(const)[1], value & 0xFFFFFFFF]
        for i in (1, 2):
            bias = operand(select, i)
            sub = operand(bias, 0)
            for old in [bias, sub, operand(sub, 0), operand(sub, 1)]:
                deleted.add(key(old))
        _, out, hi, _, _ = slot(select)
        edits[key(select)] = ["vselect", out, hi, slot(mult)[1], slot(minus)[1]]
        _, out, ptr, _, bias = slot(middle)
        edits[key(middle)] = ["+", out, ptr, bias]
        input_slots.add((middle["cycle"], out))
        _, out, lo, _, previous = slot(final)
        edits[key(final)] = ["-", out, previous, lo]
    if len(groups) != 32 or Counter(e for _, e, _ in deleted) != {"valu": 2, "alu": 5}:
        raise ValueError("unexpected shared setup")
    if integration:
        setup = defaultdict(list)
        # Raw header and geometry constants in the shared width-four prefix.
        # Dedicated 8, 3, 16 are present before bundle four.
        setup[4] += [["*", 1500, 633, 1], ["+", 1501, 633, 57]]
        setup[5] += [["-", 1502, 1500, 1501], ["-", 1503, 1500, 57]]
        # Reuse the removed R9 scalar/broadcast sites on their original engines.
        alu = defaultdict(list)
        valu = []
        for pos in sorted(deleted):
            if pos[1] == "alu":
                alu[pos[0]].append(pos)
            else:
                valu.append(pos)
        if {t: len(v) for t, v in alu.items()} != {12: 1, 13: 2, 14: 2}:
            raise ValueError("R9 scalar setup shape changed")
        for pos, inst in [
            (alu[12][0], ["*", 1504, 5, 1526]),
            (alu[13][0], ["-", 1504, 6, 1504]),
            (alu[14][0], ["-", 1505, 1504, 1503]),
            (alu[14][1], ["-", 1506, 1504, 1502]),
            (valu[0], ["vbroadcast", 1484, 1505]),
            (valu[1], ["vbroadcast", 1492, 1506]),
        ]:
            deleted.remove(pos)
            edits[pos] = inst
        count = 0
        for o in ssa["ssa_ops"]:
            info = o["source_info"]
            if info["round"] != 7 or info["phase"] != "tree_access" or o["opcode"] != "vselect":
                continue
            high = slot(o)
            edits[key(o)] = ["vselect", high[1], high[2], 1484, 1492]
            g = info["group"]
            ms = [
                m
                for m in ssa["ssa_ops"]
                if m["source_info"]["round"] == 7
                and m["source_info"]["group"] == g
                and m["source_info"]["phase"] == "tree_access"
                and m["opcode"] == "multiply_add"
            ]
            first, second = ms
            if operand(first, 2) != o or operand(second, 2) != first:
                raise ValueError("unexpected R7 chain")
            a, b = slot(first), slot(second)
            edits[key(first)] = [a[0], a[1], a[2], 1511, a[4]]
            edits[key(second)] = [b[0], b[1], b[2], 1473, b[4]]
            count += 1
        if count != 32:
            raise ValueError("unexpected group count")
        return edits, deleted, dict(setup)
    rewritten = []
    for t, b in enumerate(tape):
        rewritten.append(
            {
                e: [edits.get((t, e, i), s) for i, s in enumerate(slots) if (t, e, i) not in deleted]
                for e, slots in b.items()
            }
        )
    return rewritten, input_slots


def test(model, tape, ports, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inputs)
    m = model.Machine(mem, tape, model.DebugInfo({}), n_cores=1)
    m.enable_pause = False
    m.enable_debug = False
    valu = m.valu
    count = 0
    slab = mem[5]

    def replacement(core, *slot):
        nonlocal count
        if (m.cycle, slot[1]) not in ports:
            return valu(core, *slot)
        _, out, ptr, bias = slot
        original = core.scratch[ptr : ptr + 8]
        row = [divmod(v - slab - 120, 3) for v in original]
        if any(remainder or not 0 <= index < 128 for index, remainder in row):
            raise ValueError("incoming D7 coordinate")
        core.scratch[ptr : ptr + 8] = [slab + 4 * index - 5 for index, _ in row]
        try:
            valu(core, *slot)
        finally:
            core.scratch[ptr : ptr + 8] = original
        count += 1

    m.valu = replacement
    m.run()
    expected = list(model.reference_kernel2(mem))[-1]
    if m.mem[:slab] != expected[:slab] or m.mem[slab + 256 :] != expected[slab + 256 :] or count != 32:
        raise ValueError("incorrect physical tape")
    return {"layout": model.__name__, "seed": seed, "cycles": m.cycle, "adapted_pointer_vectors": count}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    args = p.parse_args()
    tape = read(
        args.directory, "native.kernel.json", "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
    )["instrs"]
    ssa = read(args.directory, "native.ssa.json", "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b")
    code, hooks = variant(tape, ssa)
    for model in (problem, frozen_problem):
        for seed in (123, 9241):
            print(json.dumps(test(model, code, hooks, seed)))
