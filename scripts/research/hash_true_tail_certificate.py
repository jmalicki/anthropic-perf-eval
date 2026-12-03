"""Finite exclusions for absorbing the true-hash repair into the hash core."""

import argparse
from collections import Counter
import hashlib
from itertools import combinations_with_replacement, product
import json
import operator
from pathlib import Path
import random

import z3

from scripts.public_hash_trace import profile_instructions
from upstream.tests.frozen_problem import HASH_STAGES, myhash


C0, C1, C2, C3, C4, C5 = (stage[1] for stage in HASH_STAGES)
MASK = (1 << 32) - 1
WIDTH = 11
PACKED_DIGEST = "dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3"
GATES = {"xor": operator.xor, "and": operator.and_, "or": operator.or_}


def target(x):
    """Word before the common shift-XOR when its result must be the true hash."""
    e = 9 * ((33 * x + C2 + C3) ^ (16896 * x + (C2 << 9))) + C4
    return (e ^ (C5 ^ (C5 >> 16))) & MASK


def sample_words(width, initial):
    stride = 1 << max(0, width - (initial.bit_length() - 1))
    return [x for x in range(1 << width) if x < initial or x % stride in (0, 3)]


def outcome(solver):
    statistics = solver.statistics()
    before = statistics.get_key_value("rlimit count") if "rlimit count" in statistics.keys() else 0
    result = solver.check()
    answer = {
        "result": str(result),
        "solver_resource_units": solver.statistics().get_key_value("rlimit count") - before,
    }
    if result == z3.unknown:
        answer["reason"] = solver.reason_unknown()
    return answer


def solver_at(limit):
    solver = z3.Solver()
    solver.set(rlimit=limit)
    return solver


def prove_fold(limit):
    word = z3.BitVec("word", 32)

    def fold(x):
        return x ^ z3.LShR(x, 16)

    solver = solver_at(limit)
    solver.add(fold(word ^ (C5 ^ (C5 >> 16))) != fold(word) ^ C5)
    return outcome(solver)


def common_head_taps(mode, width, limit):
    """Two affines and an affine decoder, with retunable or split head masks."""
    a, c, b, d, m, n, k = z3.BitVecs("a c b d m n k", width)
    solver = solver_at(limit)
    # Branch complements can normalize both biases even. The two slopes must
    # differ in parity, and the decoder must be odd. Complementing the input
    # to a retunable branch also lets us fix the adjustable mask even.
    solver.add(a & 1 == 1, b & 1 == 0, c & 1 == 0, d & 1 == 0, m & 1 == 1, k & 1 == 0)
    words = sample_words(width, 64)
    mask_left = C1 if mode == "odd_raw" else k
    mask_right = C1 if mode == "even_raw" else k
    for x in words:
        left = a * (x ^ mask_left) + c
        right = b * (x ^ mask_right) + d
        solver.add(m * (left ^ right) + n == target(x))
    return {"width": width, "sample_count": len(words), **outcome(solver)}


def polynomial_xor(limit):
    # Three FMAs can at most double a polynomial's degree three times.
    left = [z3.BitVec(f"left_{i}", WIDTH) for i in range(9)]
    right = [z3.BitVec(f"right_{i}", WIDTH) for i in range(9)]
    solver = solver_at(limit)
    words = sample_words(WIDTH, 64)
    for x in words:
        l = sum(coef * x**i for i, coef in enumerate(left))
        r = sum(coef * x**i for i, coef in enumerate(right))
        solver.add(l ^ r == target(x))
    return {"width": WIDTH, "sample_count": len(words), **outcome(solver)}


def gate_then_fma(limit):
    refs = ("input", "left", "right", "joined", "constant")
    samples = {0, 1, 2, 3, 4, 5, 6, 7, *range(8, 32, 3), *range(31, 1 << WIDTH, 1 << (WIDTH - 5))}
    for gate in GATES:
        for (first, second), addend in product(combinations_with_replacement(refs, 2), refs):
            shape = first, second, addend
            if "joined" not in shape or (first == second == "constant"):
                continue
            a, c, b, d, multiplier, bias = z3.BitVecs("a c b d multiplier bias", WIDTH)
            solver = solver_at(limit)
            for x in sorted(samples):
                left, right = a * x + c, b * x + d
                values = {"input": x, "left": left, "right": right, "joined": GATES[gate](left, right)}
                m1 = values.get(first, multiplier)
                m2 = values.get(second, multiplier)
                y = values.get(addend, bias)
                solver.add(m1 * m2 + y == target(x))
            yield {
                "gate": gate,
                "fma": shape,
                "width": WIDTH,
                "sample_count": len(samples),
                **outcome(solver),
            }


def two_gates(limit):
    words = sample_words(WIDTH, 32)
    for inner, outer, wiring, third in product(GATES, GATES, ("join_first", "join_last"), ("input", "constant")):
        a, c, b, d, k = z3.BitVecs("a c b d k", WIDTH)
        solver = solver_at(limit)
        for x in words:
            left, right = a * x + c, b * x + d
            extra = x if third == "input" else k
            operands = (left, right, extra) if wiring == "join_first" else (left, extra, right)
            p, q, r = operands
            solver.add(GATES[outer](GATES[inner](p, q), r) == target(x))
        yield {
            "gates": [inner, outer],
            "wiring": wiring,
            "third": third,
            "width": WIDTH,
            "sample_count": len(words),
            **outcome(solver),
        }


def head_parity(limit):
    """An arbitrary triangular middle permutation still has fixed parity polarity."""
    width = 20
    mask = (1 << width) - 1
    rng = random.Random(0)
    words = {0, mask, *range(32)}
    words.update(base ^ (1 << bit) for bit in range(width) for base in (0, mask))
    words.update(rng.randrange(1 << width) for _ in range(64))
    for repair in (C5, C5 ^ MASK):
        a, c = z3.BitVecs("a c", width)
        solver = solver_at(limit)
        solver.add(a & 1 == 1)
        for x in sorted(words):
            bit = ((4097 * (x ^ repair) + C0) >> 19) & 1
            # Flipping this bit can be modeled by changing c by 2^19.
            solver.add(z3.Extract(19, 19, a * x + c) == bit)
        yield {"mask": hex(repair), "width": width, "sample_count": len(words), **outcome(solver)}


def cover_round_residues():
    """Use legal 30-bit inputs and an all-zero tree to cover the selected rounds."""
    needed = {r: set(range(1 << WIDTH)) for r in (8, 9, 15)}
    for initial in range(1 << 16):
        word = initial
        for r in range(16):
            if r in needed:
                head = (4097 * word + C0) & MASK
                needed[r].discard((head ^ (head >> 19) ^ C1) & ((1 << WIDTH) - 1))
            word = myhash(word)
        if not any(needed.values()):
            return initial + 1
    raise ValueError("legal sample construction did not cover every suffix residue")


def tape_census(path):
    code = json.loads(path.read_bytes())["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    if digest != PACKED_DIGEST:
        raise ValueError(f"expected packed 881 instruction digest {PACKED_DIGEST}, got {digest}")
    result = profile_instructions(code)
    matches = result["matches"]
    repair = [sum(matches[tag]["by_round"][r] for tag in ("tail C5 into e", "tail restore lazy")) for r in range(16)]
    return {"source_sha256": digest, "cycles": result["cycles"], "repair_lanes_by_round": repair}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packed-tape", type=Path)
    parser.add_argument("--rlimit", type=int, default=25_000_000)
    args = parser.parse_args()
    if args.rlimit < 1:
        parser.error("--rlimit must be positive")
    limit = args.rlimit
    cases = {
        "common_fold_identity": [prove_fold(limit)],
        "head_taps": [
            {"mode": mode, **common_head_taps(mode, width, limit)}
            for mode, width in (("shared", WIDTH), ("odd_raw", 4), ("even_raw", WIDTH))
        ],
        "xor_of_polynomials": [polynomial_xor(limit)],
        "gate_then_fma": list(gate_then_fma(limit)),
        "two_gates": list(two_gates(limit)),
        "head_parity": list(head_parity(limit)),
    }
    outcomes = {name: dict(Counter(row["result"] for row in rows)) for name, rows in cases.items()}
    report = {
        "z3_version": z3.get_version_string(),
        "rlimit_per_query": limit,
        "outcomes": outcomes,
        "cases": cases,
        "legal_initial_values_for_suffix_residue_coverage": cover_round_residues(),
    }
    if args.packed_tape:
        report["packed_tape"] = tape_census(args.packed_tape)
    print(json.dumps(report, indent=2))
    return 0 if all(set(counts) == {"unsat"} for counts in outcomes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
