"""Compile record layout and field-recovery alternatives, then replay CP-SAT's schedules."""

import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "product-record-placement"))
from compare import Program, solve
import ortools
import problem
from upstream.tests import frozen_problem
from solver.count_bounds.record_field import ProjectedRecordRead

WIDTH = 8
ARENA = 128
IMAGE = 512
DATA = 800
RESULT = 920
CAPACITY = {e: problem.SLOT_LIMITS[e] for e in ("alu", "valu", "load", "store", "flow")}


class Kernel(Program):
    def __init__(self):
        super().__init__(warm=False)
        self.input_words = self.next_word = 0
        self.literals = {}
        self.writers = {}

    def literal(self, number):
        number &= 0xFFFFFFFF
        if number not in self.literals:
            self.literals[number] = self.emit("load", ("const", self.reserve(1), number))
        return self.literals[number]

    def const(self, number):
        number &= 0xFFFFFFFF
        if number not in self.constants:
            self.constants[number] = self.vector("vbroadcast", self.literal(number))
        return self.constants[number]

    def write_at(self, addr, value):
        if addr in self.writers:
            raise ValueError("overlapping staged fields")
        self.emit("store", ("store", self.literal(addr), value))
        self.writers[addr] = len(self.ops) - 1

    def load(self, address, possible, wide=False):
        width = WIDTH if wide else 1
        reg = self.emit("load", ("vload" if wide else "load", self.reserve(width), address))
        self.ops[-1].parents.update(
            self.writers[p + i] for p in possible for i in range(width) if p + i in self.writers
        )
        return reg

    def projected_read(self, node, cursor, coordinate):
        """Lower the shared record-read node after its field uses have been rewritten."""
        offsets = node.loaded_offsets
        if any(not 0 <= offset < WIDTH for offset in offsets):
            raise ValueError("record field outside one machine read")
        generated = (
            node.expression.emit(coordinate, vector=self.vector, constant=self.const) if node.expression else None
        )
        addresses = {addr for addr, _ in node.rows}
        result = []
        for lane in range(WIDTH):
            record = self.load(cursor + lane, addresses, wide=max(offsets) > 0) if offsets else None
            pointer = generated + lane if generated is not None else record + node.field
            result.append((pointer, tuple(record + i for i in node.payload)))
        return result


def coords(shape):
    rows = {}
    for j, a, b in product(range(2), repeat=3):
        rank = 4 * j + 2 * a + b
        if shape == "signed":
            parent = ARENA + 32 + 64 * j
            cursor = parent + (10 if a else -12) * (b - 2)
        else:
            parent = ARENA + 42 + 20 * j
            cursor = parent + 5 * (2 * a + b - 8)
        rows[rank] = (parent, cursor)
    return rows


def nested(shape, provider):
    recover = provider != "stored"
    p = Kernel()
    c, v = p.const, p.vector
    rows = coords(shape)
    field = {r: DATA + 7 * (7 - r) for r in rows}
    read = ProjectedRecordRead(1, (0,), tuple((cursor, field[r]) for r, (_, cursor) in rows.items()))
    if recover:
        read = read.recover(rows.keys() if provider == "rank" else None)
        if read is None:
            return None
    # Same input image for every arm. Stage the parent salt, child payload,
    # and any surviving pointer field with actual machine stores.
    row_words = p.load(p.literal(IMAGE), [IMAGE], wide=True)
    salts = p.load(p.literal(IMAGE + 8), [IMAGE + 8], wide=True)
    for j in range(2):
        p.write_at(rows[4 * j][0], salts + j)
    for r, (_, cursor) in rows.items():
        p.write_at(cursor, row_words + r)
        if read.field in read.loaded_offsets:
            p.write_at(cursor + read.field, p.literal(field[r]))
    raw = [p.load(p.literal(i * 8), [i * 8], wide=True) for i in range(3)]
    j, a = [v("&", x, c(1)) for x in raw[:2]]
    parents = {s for s, _ in rows.values()}
    parent = v("multiply_add", j, c(64 if shape == "signed" else 20), c(rows[0][0]))
    salt = p.reserve(WIDTH)
    for i in range(WIDTH):
        x = p.load(parent + i, parents)
        p.emit("alu", ("^", salt + i, raw[2] + i, x))
    if shape == "signed":
        factor = v("vselect", a, c(10), c(-12))
        cursor = v("multiply_add", v("|", salt, c(-2)), factor, parent)
    else:
        # The low-bit OR supplies b-2. (2*a + b-2) - 6 = 2*a+b-8.
        digit = v("multiply_add", a, c(2), v("|", salt, c(-2)))
        cursor = v("multiply_add", v("-", digit, c(6)), c(5), parent)
    if provider == "rank":
        # Price rebuilding the ordinal from the same original decisions, even
        # when the current physical layout cannot carry the downstream field.
        prefix = v("multiply_add", j, c(2), a)
        rank = v("multiply_add", prefix, c(2), v("&", salt, c(1)))
        coordinate = rank
    else:
        coordinate = cursor
    result = p.reserve(WIDTH)
    for i, (pointer, (rec,)) in enumerate(p.projected_read(read, cursor, coordinate)):
        other = p.load(pointer, field.values())
        p.emit("alu", ("^", result + i, other, rec))
    p.emit("store", ("vstore", p.literal(RESULT), result))
    return p


def pixels(recover, need_payload):
    # Immutable scanline descriptors with an input cursor into an interleaved
    # image. The sidecar column is a mirror across the eight descriptors.
    p = Kernel()
    cursor = p.load(p.literal(0), [0], wide=True)
    rows = {IMAGE + 9 * i: DATA + 3 * (7 - i) for i in range(8)}
    read = ProjectedRecordRead(0, (1,) if need_payload else (), tuple(rows.items()))
    if recover:
        read = read.recover()
    result = p.reserve(WIDTH)
    for i, (pointer, payload) in enumerate(p.projected_read(read, cursor, cursor)):
        if need_payload:
            tap = p.emit("alu", ("&", p.reserve(1), payload[0], p.literal(1)))
            pointer = p.emit("alu", ("+", p.reserve(1), pointer, tap))
        sample = p.load(
            pointer, {address + tap for address in rows.values() for tap in range(2 if need_payload else 1)}
        )
        if need_payload:
            p.emit("alu", ("+", result + i, sample, payload[0]))
        else:
            # Use the same result operation in both arms and keep the inputs
            # fully ordinary even when only the sidecar sample is requested.
            p.emit("alu", ("^", result + i, sample, cursor + i))
    p.emit("store", ("vstore", p.literal(RESULT), result))
    return p


def replay(tape, workload):
    reached = set()
    for seed in (7, 123, 9241, 0):
        rng = random.Random(seed)
        mem = [rng.getrandbits(32) for _ in range(1024)]
        if workload == "nested":
            if seed == 0:
                # Make each lane exercise a different logical row, while leaving
                # the unrelated input bits and record payloads randomized.
                for i in range(WIDTH):
                    j, a, b = i >> 2, (i >> 1) & 1, i & 1
                    mem[i] = mem[i] & ~1 | j
                    mem[8 + i] = mem[8 + i] & ~1 | a
                    mem[16 + i] = mem[16 + i] & ~1 | (b ^ (mem[IMAGE + 8 + j] & 1))
            target = []
            for i in range(WIDTH):
                j, a = mem[i] & 1, mem[8 + i] & 1
                b = (mem[16 + i] ^ mem[IMAGE + 8 + j]) & 1
                rank = 4 * j + 2 * a + b
                reached.add(rank)
                target.append(mem[IMAGE + rank] ^ mem[DATA + 7 * (7 - rank)])
            # Only the private staging arena may differ between layouts.
            mutable = set(range(ARENA, ARENA + 128))
        else:
            mutable = set()
            for rank in range(8):
                mem[IMAGE + 9 * rank] = DATA + 3 * (7 - rank)
            for i in range(WIDTH):
                rank = i if seed == 0 else rng.randrange(8)
                reached.add(rank)
                mem[i] = IMAGE + 9 * rank
            target = [
                (mem[mem[q] + (mem[q + 1] & 1)] + mem[q + 1]) & 0xFFFFFFFF
                if workload == "pixels-payload"
                else mem[mem[q]] ^ q
                for q in mem[:8]
            ]
        mutable.update(range(RESULT, RESULT + WIDTH))
        for machine in (problem, frozen_problem):
            sim = machine.Machine(mem.copy(), tape, machine.DebugInfo({}))
            sim.run()
            assert sim.cycle == len(tape) and sim.mem[RESULT : RESULT + WIDTH] == target
            assert all(a == b for i, (a, b) in enumerate(zip(sim.mem, mem, strict=True)) if i not in mutable)

    assert reached == set(range(8))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--bounds", choices=("windows", "none", "counts", "floor"), default="windows")
    args = parser.parse_args()
    for workload in ("nested", "pixels-payload", "pixels-sidecar"):
        if workload == "nested":
            choices = {}
            for shape in ("signed", "linear"):
                for provider in ("stored", "cursor", "rank"):
                    program = nested(shape, provider)
                    if program is not None:
                        choices[f"{shape}-{provider}"] = program
            arms = {
                name: [key]
                for name, key in [
                    ("original", "signed-stored"),
                    ("layout-only", "linear-stored"),
                    ("original-rank", "signed-rank"),
                    ("linear-rank", "linear-rank"),
                    ("forced", "linear-cursor"),
                ]
            }
            arms["open"] = list(choices)
        else:
            choices = {name: pixels(name == "recover", workload == "pixels-payload") for name in ("stored", "recover")}
            arms = {"original": ["stored"], "forced": ["recover"], "open": list(choices)}
        for arm, names in arms.items():
            if args.bounds != "windows" and arm != "open":
                continue
            chosen, tape, proof = solve(
                {n: choices[n] for n in names},
                args.budget,
                capacities=CAPACITY,
                bounds=args.bounds,
            )
            replay(tape, workload)
            print(
                json.dumps(
                    dict(
                        workload=workload,
                        arm=arm,
                        chosen=chosen,
                        budget=args.budget,
                        version=ortools.__version__,
                        bounds=args.bounds,
                        max_scratch_word=choices[chosen].next_word - 1,
                        issues=Counter(o.engine for o in choices[chosen].ops),
                        **proof,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
