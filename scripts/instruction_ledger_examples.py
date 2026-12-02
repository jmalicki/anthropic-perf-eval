"""Produce replayable instruction-selection proof ledgers for two real word idioms."""

import argparse
import json
from collections import Counter
from itertools import product

from scripts.study_hash_fanout import C1, L, M2, reconvergence, unmasked_mix
from verification.instruction_ledger import Ledger, Operation, Program
from verification.rewrites import merged_stage_constants


OPERATIONS = {
    "+": Operation(2, "(a + b) modulo 2^w", lambda a, b: a + b),
    "^": Operation(2, "bitwise XOR of a and b", lambda a, b: a ^ b),
    "multiply_add": Operation(3, "(a * b + c) modulo 2^w", lambda a, b, c: a * b + c),
}


def element_address():
    ledger = Ledger(
        "affine element address",
        32,
        ("base", "i"),
        "base + 4*i + 12",
        "one exact address word consumed by a load; object bounds are external",
        lambda base, i: base + 4 * i + 12,
        OPERATIONS,
        tuple(product((0, 1, 2, 3), repeat=2)),
    )
    for program in ledger.cheap_programs(2):
        ledger.check(program)
    ledger.check(Program((("multiply_add", "i", 4, "base"), ("+", "@0", 12)), "@1"))
    return ledger


def hash_fanout():
    """The low-word obstruction and trace motif identified in study_hash_fanout."""
    representatives = {}
    for v in range(429):
        x = unmasked_mix(v)
        representatives.setdefault(x & 255, (x,))
    assert len(representatives) == 256
    # reconvergence() is written for Python ints. Bit-vector operands implement
    # the same additions, XORs, multiplications and left shifts modulo the width.
    ledger = Ledger(
        "merged hash fanout",
        32,
        ("x",),
        "F(x) = merged stages 2 and 3 at x XOR C1",
        "one exact reconverged word fed to the next affine stage; no branch output",
        reconvergence,
        OPERATIONS,
        tuple(representatives.values()),
    )
    left_m, left_b, right_m, right_b = merged_stage_constants(2)
    assert (left_m, right_m) == (M2, M2 << L)
    ledger.check(
        Program(
            (
                ("^", "x", C1),
                ("multiply_add", "@0", left_m, left_b),
                ("multiply_add", "@0", right_m, right_b),
                ("^", "@1", "@2"),
            ),
            "@3",
        )
    )
    pair = (("multiply_add", "x", "$a", "$b"), ("multiply_add", "x", "$c", "$d"), ("^", "@0", "@1"))
    ledger.check(Program(pair, "@2"), low_bits=4)
    ledger.check(Program((*pair, ("^", "@2", "$mask"), ("+", "@3", "$bias")), "@4"), low_bits=8)
    ledger.register(Program((*pair, ("multiply_add", "@2", "$scale", "$bias")), "@3"))
    return ledger


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="print every structural obligation and its evidence")
    args = ap.parse_args()
    reports = [case().report() for case in (element_address, hash_fanout)]
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for row in reports:
            counts = Counter(r["status"] for r in row["rows"])
            print(
                f"{row['task']}: verified upper {row['verified_upper']}, "
                f"certified minimum {row['certified_minimum']}, {dict(counts)}"
            )


if __name__ == "__main__":
    main()
