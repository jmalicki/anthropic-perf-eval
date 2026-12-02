"""Check a shared-input hash rewrite and count its motif in scheduled machine code."""

import argparse
import gzip
import json
import random
from collections import Counter
from pathlib import Path

import z3

from problem import HASH_STAGES
from verification.memory_alias import SymbolicKernel


C0, C1, C2, C3 = [row[1] for row in HASH_STAGES[:4]]
M0, M2 = [1 + (1 << HASH_STAGES[i][4]) for i in (0, 2)]
R, L = HASH_STAGES[1][4], HASH_STAGES[3][4]
WORD_MASK = (1 << 32) - 1


def first_affine(x):
    return (M0 * x + C0) & WORD_MASK


def unmasked_mix(x):
    p = first_affine(x)
    return p ^ (p >> R)


def reconvergence(x):
    b = x ^ C1
    return (M2 * b + C2 + C3) ^ ((M2 * b + C2) << L)


def check_absorption(width, free_bias):
    """A solution on 32 bits would solve these reachable low-word equations."""
    modulus = 1 << width
    reachable = set()
    for last_input in range(4096):
        reachable.add(unmasked_mix(last_input) % modulus)
        if len(reachable) == modulus:
            break
    assert len(reachable) == modulus
    a, b, c, d, k, f = z3.BitVecs("a b c d k f", width)
    solver = z3.SolverFor("QF_BV")
    for x in sorted(reachable):
        out = (a * x + b) ^ (c * x + d) ^ k
        if free_bias:
            out += f
        solver.add(out == reconvergence(x) % modulus)
    result = solver.check()
    print(
        f"fanout width={width} all residues reached by input {last_input}, free_xor=True free_add={free_bias} {result}"
    )
    assert result == z3.unsat


def check_stage_one():
    """Each UNSAT sample subset rules out the entire corresponding constant family."""
    rng = random.Random(19)
    samples = [0, 1, 2, 3, 4, 8, 16, 32, 64, 128, 256] + [rng.getrandbits(30) for _ in range(8)]
    m, b = z3.BitVecs("slope offset", 32)
    forms = {
        "F(x) ^ (F(x) >> s)": lambda x, f, s: f ^ z3.LShR(f, s),
        "F(x ^ (x >> s))": lambda x, f, s: m * (x ^ z3.LShR(x, s)) + b,
        "x ^ (F(x) >> s)": lambda x, f, s: x ^ z3.LShR(f, s),
        "F(x) ^ (x >> s)": lambda x, f, s: f ^ z3.LShR(x, s),
    }
    for name, form in forms.items():
        counts = Counter()
        for shift in range(33):
            solver = z3.SolverFor("QF_BV")
            solver.set(timeout=15_000)
            for point in samples:
                x = z3.BitVecVal(point, 32)
                solver.add(form(x, m * x + b, shift) == (unmasked_mix(point) ^ C1))
            counts[str(solver.check())] += 1
        print(name, dict(counts))
        assert counts == {"unsat": 33}


def count_kernel(path):
    """Match the reconverging FMAs and their common masked shift-XOR value across lanes."""
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as f:
        bundles = json.load(f)["instrs"]
    terms = SymbolicKernel(bundles).run().terms
    defs = terms.defs

    def affine(t):
        op = defs[t]
        if op[0] == "fma":
            a, b, c = op[1:]
            for x, k in ((a, b), (b, a)):
                if terms.const_value(k) is not None:
                    return x, terms.const_value(k), terms.const_value(c)
        return None, None, None

    def xor_leaves(t):
        if defs[t][0] == "^":
            return xor_leaves(defs[t][1]) + xor_leaves(defs[t][2])
        return [t]

    sites = 0
    for op in defs:
        if op[0] != "^":
            continue
        first, second = (affine(t) for t in op[1:])
        x = first[0]
        if x is None or x != second[0]:
            continue
        if {first[1:], second[1:]} != {(M2, (C2 + C3) & WORD_MASK), (M2 << L, (C2 << L) & WORD_MASK)}:
            continue
        leaves = xor_leaves(x)
        for shift in leaves:
            term = defs[shift]
            if term[0] == ">>" and terms.const_value(term[2]) == R:
                if sorted(leaves) == sorted([shift, term[1], terms.const(C1)]):
                    sites += 1
                    break
    print(f"{path.name}: {len(bundles)} bundles, {sites} distinct lane expressions")
    return sites


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, action="append", default=[])
    args = parser.parse_args()
    check_absorption(width=4, free_bias=False)
    check_absorption(width=8, free_bias=True)
    check_stage_one()
    for path in args.kernel:
        count_kernel(path)


if __name__ == "__main__":
    main()
