"""Emit complete reduced traversals with packed or parity-window leaf consumers."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem as frozen

STANDARD = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
HALF = {"alu": 6, "valu": 3, "load": 1, "store": 1, "flow": 1}


@dataclass
class Group:
    value: int
    idx: int
    addr: int
    node: int
    a: int
    b: int
    bit: int
    dst: int
    records: int
    left: int
    right: int


class Emitter:
    def __init__(self, capacities):
        if capacities.keys() != STANDARD.keys() or any(
            type(n) is not int or not 1 <= n <= STANDARD[e] for e, n in capacities.items()
        ):
            raise ValueError("expect positive issue capacities within the frozen ISA")
        self.limits, self.code, self.used = capacities, [], 0

    def alloc(self, width=1):
        start = self.used
        self.used += width
        if self.used > frozen.SCRATCH_SIZE:
            raise ValueError("shape exceeds scratch")
        return start

    def phase(self, **work):
        """Schedule mutually independent slots, chunking each engine at its own limit."""
        work = {e: list(ops) for e, ops in work.items()}
        for t in range(max(((len(v) + self.limits[e] - 1) // self.limits[e] for e, v in work.items()), default=0)):
            self.code.append(
                {
                    e: ops[t * self.limits[e] : (t + 1) * self.limits[e]]
                    for e, ops in work.items()
                    if t * self.limits[e] < len(ops)
                }
            )


def compile_kernel(height, batch, overlap, caps):
    if not 2 <= height <= 6 or batch < 8 or batch % 8:
        raise ValueError("complete tree height 2..6 and positive whole vector groups required")
    p = Emitter(caps)
    groups = [
        Group(*(p.alloc(8) for _ in range(7)), p.alloc(), p.alloc(32 if overlap else 64), p.alloc(8), p.alloc(8))
        for _ in range(batch // 8)
    ]
    tree, vals, ht, hv = [p.alloc() for _ in range(4)]
    tree_v = p.alloc(8)
    # The last two complete tree layers have exactly three words per parent.
    rows = 2 ** (height - 1)
    first = rows - 1
    count = 3 * rows
    table, table_v = p.alloc(), p.alloc(8)
    originals, addresses = p.alloc(count), p.alloc(count)
    numbers = {0, 1, 2, 3, first}
    for op, v, combine, shift, amount in frozen.HASH_STAGES:
        numbers.update((v, amount))
        if (op, combine, shift) == ("+", "+", "<<"):
            numbers.add(1 + (1 << amount))
    scalars = {k: p.alloc() for k in sorted(numbers)}
    vectors = {k: p.alloc(8) for k in sorted(numbers)}
    p.phase(load=[("const", ht, 4), ("const", hv, 6)] + [("const", a, k) for k, a in scalars.items()])
    p.phase(
        load=[("load", tree, ht), ("load", vals, hv)], valu=[("vbroadcast", vectors[k], a) for k, a in scalars.items()]
    )
    p.phase(
        flow=[("add_imm", table, tree, first)] + [("add_imm", g.dst, vals, 8 * i) for i, g in enumerate(groups)],
        valu=[("vbroadcast", tree_v, tree)],
    )
    p.phase(
        flow=[("add_imm", addresses + i, table, i) for i in range(count)],
        valu=[("vbroadcast", table_v, table)],
        load=[("vload", g.value, g.dst) for g in groups],
    )
    p.phase(
        load=[("load", originals + i, addresses + i) for i in range(count)],
        valu=[("vbroadcast", g.idx, scalars[0]) for g in groups],
    )
    fields = (1, 2, 0) if overlap else (0, 1, 2)
    writes = []
    for row in range(rows):
        sources = (row, rows + 2 * row, rows + 2 * row + 1)
        writes.extend(("store", addresses + 3 * row + i, originals + sources[f]) for i, f in enumerate(fields))
    p.phase(store=writes)

    def hash_values():
        for op, v, combine, shift, amount in frozen.HASH_STAGES:
            if (op, combine, shift) == ("+", "+", "<<"):
                p.phase(
                    valu=[("multiply_add", g.value, g.value, vectors[1 + (1 << amount)], vectors[v]) for g in groups]
                )
            else:
                p.phase(
                    valu=[
                        slot
                        for g in groups
                        for slot in ((op, g.a, g.value, vectors[v]), (shift, g.b, g.value, vectors[amount]))
                    ]
                )
                p.phase(valu=[(combine, g.value, g.a, g.b) for g in groups])

    def next_idx():
        p.phase(
            valu=[
                slot
                for g in groups
                for slot in (("&", g.bit, g.value, vectors[1]), ("multiply_add", g.idx, g.idx, vectors[2], vectors[1]))
            ]
        )
        p.phase(valu=[("+", g.idx, g.idx, g.bit) for g in groups])

    for depth in range(height - 1):
        p.phase(valu=[("+", g.addr, tree_v, g.idx) for g in groups])
        p.phase(load=[("load", g.node + i, g.addr + i) for g in groups for i in range(8)])
        p.phase(valu=[("^", g.value, g.value, g.node) for g in groups])
        hash_values()
        next_idx()
    p.phase(valu=[("-", g.idx, g.idx, vectors[first]) for g in groups])
    p.phase(valu=[("multiply_add", g.addr, g.idx, vectors[3], table_v) for g in groups])
    start_packet = len(p.code)
    # Streaming root XORs issue with the following loads when capacity permits.
    jobs = [(g, i, g.records + (16 * (i % 2) + 2 * (i // 2) if overlap else 8 * i)) for g in groups for i in range(8)]
    previous = []
    for j in range(0, len(jobs), caps["load"]):
        chunk = jobs[j : j + caps["load"]]
        p.phase(load=[("vload", b, g.addr + i) for g, i, b in chunk], alu=previous)
        previous = [("^", g.value + i, g.value + i, b + (2 if overlap else 0)) for g, i, b in chunk]
    p.phase(alu=previous)
    hash_values()
    p.phase(valu=[("&", g.bit, g.value, vectors[1]) for g in groups])
    start_child = len(p.code)
    # All conditions and incoming words are ready at this interface. Pipeline
    # groups and parity streams rather than imposing an engine-wide barrier.
    readout = []

    def issue(t, engine, slot):
        while len(readout) <= t:
            readout.append({})
        readout[t].setdefault(engine, []).append(slot)

    if overlap:
        alu_cycle, used = 0, 0
        for group, g in enumerate(groups):
            for parity, dest in enumerate((g.left, g.right)):
                t = 2 * group + parity
                issue(
                    t, "flow", ("vselect", dest, g.bit + parity, g.records + 16 * parity + 1, g.records + 16 * parity)
                )
                if alu_cycle <= t:
                    alu_cycle, used = t + 1, 0
                for lane in range(parity, 8, 2):
                    issue(alu_cycle, "alu", ("^", g.value + lane, g.value + lane, dest + lane - parity))
                    used += 1
                    if used == caps["alu"]:
                        alu_cycle, used = alu_cycle + 1, 0
    else:
        issued, next_flow = 0, 0
        for g in groups:
            for lane in range(8):
                for field, dest in ((1, g.left), (2, g.right)):
                    issue(
                        issued // caps["alu"], "alu", ("^", dest + lane, g.value + lane, g.records + 8 * lane + field)
                    )
                    issued += 1
            t = max((issued - 1) // caps["alu"] + 1, next_flow)
            issue(t, "flow", ("vselect", g.value, g.bit, g.right, g.left))
            next_flow = t + 1
    p.code.extend(readout)
    end_child = len(p.code)
    hash_values()
    p.phase(
        store=[("vstore", g.dst, g.value) for g in groups]
        + [("store", addresses + i, originals + i) for i in range(count)]
    )
    return p.code, {
        "scratch_words": p.used,
        "parent_readout_through_child": end_child - start_packet,
        "child_readout": end_child - start_child,
    }


def run(height, batch, overlap, caps, seeds):
    code, region = compile_kernel(height, batch, overlap, caps)
    slots = Counter(e for bundle in code for e, ops in bundle.items() for _ in ops)
    for bundle in code:
        if any(len(ops) > caps[e] for e, ops in bundle.items()):
            raise AssertionError("emitted work exceeds the selected physical issue width")
    for model in (problem, frozen):
        for seed in seeds:
            random.seed(seed)
            tree = model.Tree.generate(height)
            batch_input = model.Input.generate(tree, batch, height + 1)
            original = model.build_mem_image(tree, batch_input)
            expected = list(model.reference_kernel2(original.copy()))[-1]
            machine = model.Machine(original.copy(), code, model.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            if machine.mem != expected or machine.cycle != len(code):
                raise AssertionError(f"whole-memory mismatch at {height=} {batch=} {overlap=} {seed=} {model=}")
    return {
        "height": height,
        "batch": batch,
        "rounds": height + 1,
        "form": "half-select" if overlap else "packed",
        "cycles": len(code),
        "capacities": caps,
        "slots": dict(slots),
        **region,
    }, code


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--heights", type=int, nargs="+", default=[3, 4, 5])
    p.add_argument("--batches", type=int, nargs="+", default=[8, 16])
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 7, 123, 9241])
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for h in args.heights:
        for b in args.batches:
            for name, caps in (("standard", STANDARD), ("half", HALF)):
                for overlap in (False, True):
                    row, tape = run(h, b, overlap, caps, args.seeds)
                    rows.append(row)
                    if args.out:
                        path = args.out / f"{h}-{b}-{name}-{row['form']}.json"
                        path.write_text(
                            json.dumps({"instrs": tape, "forest_height": h, "batch_size": b, "rounds": h + 1})
                        )
    print(json.dumps({"seeds": args.seeds, "rows": rows}))


if __name__ == "__main__":
    main()
