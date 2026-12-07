"""Matched issue models for the tagged parent cursor's D5 readout."""

import argparse
from collections import Counter
from itertools import product
import json
import math
from pathlib import Path
import random
import runpy
import sys

import problem
from solver.count_bounds.cursor_mask import cursor_masks
from upstream.tests import frozen_problem

RESEARCH = Path(__file__).resolve().parents[2]
product_controls = runpy.run_path(str(RESEARCH / "product-record-placement" / "compare.py"))
Program, solve = product_controls["Program"], product_controls["solve"]

sys.path.insert(0, str(RESEARCH / "graded-tree-d7"))
from signed_parent import tagged_child, tagged_layouts  # noqa: E402

BASE = 2048
WORDS = 8
CASES = tuple(product(range(8), (0, 1), (0, 1)))
SEEDS = (0, 123, 9241)


def finite_domain(parent_rows):
    return [
        (BASE + row, tuple(BASE + tagged_child(rank, 0, b4) for b4 in (0, 1))) for rank, row in enumerate(parent_rows)
    ]


def compile_arm(name, parent_layout, parent_rows, kind):
    p = Program(warm=False)
    emit, c = p.vector, p.const
    if kind == "ready":
        parent = 0
    else:
        bias = emit("vselect", 0, c(BASE + parent_layout.bias), c(BASE + parent_layout.bias + 64))
        step = emit("vselect", 8, c(parent_layout.steps[1]), c(parent_layout.steps[0]))
        parent = emit("multiply_add", step, emit("|", 16, c(-2)), bias)
    parents = p.records(parent, 3)
    signal = p.reserve(WORDS)
    for lane, record in enumerate(parents):
        p.emit("alu", ("^", signal + lane, record, 32 + lane))
    low = emit("&", signal, c(1))
    if name == "mask":
        [fit] = cursor_masks(finite_domain(parent_rows))
        zero, one = fit.masks
        arm = emit("vselect", low, c(one), c(zero))
        aligned = emit(fit.opcode, parent, arm)
    else:
        page = emit("&", parent, c(-16))
        if name == "original-select":
            bias = emit("vselect", low, c(139), c(143))
            aligned = emit("+", page, bias)
        elif name == "original-arithmetic":
            aligned = emit("multiply_add", low, c(-4), emit("+", page, c(143)))
        else:
            raise ValueError(name)
    child = emit("multiply_add", 24, c(-8), aligned)
    p.records(child, 3)
    return p, parent, child


def replay(compiled, tape, rows, kind, seed):
    p, parent, child = compiled
    rng = random.Random(seed)
    parent_data = {rank: [rng.getrandbits(32) for _ in range(3)] for rank in range(8)}
    child_data = {case: [rng.getrandbits(32) for _ in range(3)] for case in CASES}
    parent_words = {BASE + row + field for row in rows for field in range(3)}
    child_words = {BASE + tagged_child(*case) + field for case in CASES for field in range(3)}
    assert len(parent_words) == 24 and len(child_words) == 96 and parent_words.isdisjoint(child_words)
    for simulator, h in ((frozen_problem, 7), (problem, 8)):
        indices = h + 2047
        header = [16, 2047, 256, 10, h, indices, indices + 256, indices + 512][:h]
        mem = header + [rng.getrandbits(32) for _ in range(2047 + 512)]
        for rank, row in enumerate(rows):
            mem[BASE + row : BASE + row + 3] = parent_data[rank]
        for case in CASES:
            start = BASE + tagged_child(*case)
            mem[start : start + 3] = child_data[case]
        for start in range(0, len(CASES), WORDS):
            lanes = CASES[start : start + WORDS]
            machine = simulator.Machine(mem[:], tape, simulator.DebugInfo(scratch_map={}), n_cores=1)
            scratch = machine.cores[0].scratch
            if kind == "ready":
                scratch[0:8] = [BASE + rows[rank] for rank, _, _ in lanes]
            else:
                for bit in range(3):
                    scratch[8 * bit : 8 * (bit + 1)] = [1 - ((rank >> (2 - bit)) & 1) for rank, _, _ in lanes]
            scratch[24:32] = [b3 for _, b3, _ in lanes]
            scratch[32:40] = [(rng.getrandbits(32) & ~1) | (b4 ^ (parent_data[rank][0] & 1)) for rank, _, b4 in lanes]
            machine.run()
            assert machine.cycle == len(tape) and machine.mem == mem
            for lane, case in enumerate(lanes):
                rank, _, _ = case
                address3 = BASE + rows[rank]
                address5 = BASE + tagged_child(*case)
                assert scratch[parent + lane] == address3 and scratch[child + lane] == address5
                for (records, width), address, want in zip(
                    p.outputs, (address3, address5), (parent_data[rank], child_data[case]), strict=True
                ):
                    dest = records[lane]
                    assert scratch[dest : dest + width] == want
                    assert scratch[dest : dest + WORDS] == mem[address : address + WORDS]


def evaluate(*, parent_layout, parent_rows, kind, budget, negative=False):
    original = {
        name: compile_arm(name, parent_layout, parent_rows, kind) for name in ("original-select", "original-arithmetic")
    }
    fits = cursor_masks(finite_domain(parent_rows))
    arms = [("original", original)]
    if negative:
        assert not fits
        arms.append(("open", original))
    else:
        assert len(fits) == 1
        forced = {"mask": compile_arm("mask", parent_layout, parent_rows, kind)}
        arms += [("forced", forced), ("open", original | forced)]
    receipts = []
    for label, choices in arms:
        name, tape, proof = solve({name: entry[0] for name, entry in choices.items()}, budget)
        for seed in SEEDS:
            replay(choices[name], tape, parent_rows, kind, seed)
        p = choices[name][0]
        receipts.append(
            {
                "fixture": "negative" if negative else kind,
                "arm": label,
                "chosen": name,
                "budget": budget,
                "issued": dict(Counter(op.engine for op in p.ops)),
                "scratch_words": p.next_word,
                "seeds": SEEDS,
                "cases_per_abi_per_seed": len(CASES),
                "masks": [(fit.opcode, fit.masks) for fit in fits],
                **proof,
            }
        )
    if negative:
        assert receipts[0]["chosen"] == receipts[1]["chosen"]
        assert receipts[0]["graph_sha256"] == receipts[1]["graph_sha256"]
        assert receipts[0]["tape_sha256"] == receipts[1]["tape_sha256"]
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=1.0)
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("expected a positive finite deterministic budget")
    layout = next(tagged_layouts())
    rows = [layout.row(rank) for rank in range(8)]
    negative = rows.copy()
    # Same page and live parent payload, but one valid cursor now has bit 2 set.
    # The b4=1 child address would have to clear it. OR cannot do that.
    negative[1] |= 4
    for kind in ("ready", "cold"):
        for row in evaluate(parent_layout=layout, parent_rows=rows, kind=kind, budget=args.budget):
            print(json.dumps(row), flush=True)
    for row in evaluate(parent_layout=layout, parent_rows=negative, kind="ready", budget=args.budget, negative=True):
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
