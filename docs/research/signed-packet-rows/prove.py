"""Prove a signed packet stride carry under the same wrapping word semantics as the compiler."""

import json

from z3 import BitVecs, Solver, unsat


def main():
    modulus = 1 << 32
    a, b, old_offset, new_offset, row, suffix = BitVecs("a b old_offset new_offset row suffix", 32)
    checked = 0
    strides = (*range(-8, 0), *range(1, 9))
    for old_stride in strides:
        even = abs(old_stride) & -abs(old_stride)
        for target_stride in strides:
            for levels in (2, 3):
                span = 1 << levels
                numerator = target_stride * span
                if numerator % even:
                    continue
                multiplier = (numerator // even * pow(old_stride // even, -1, modulus)) % modulus
                pointer = a + old_offset + old_stride * row
                expected = b + new_offset + target_stride * (span * row + span - 1 - suffix)
                bias = b + new_offset + target_stride * (span - 1) - multiplier * (a + old_offset)
                actual = multiplier * pointer + bias - target_stride * suffix
                solver = Solver()
                solver.add(actual != expected)
                assert solver.check() == unsat, (old_stride, target_stride, levels)
                checked += 1
    print(json.dumps(dict(word_bits=32, verified_geometries=checked, ascending_unit=1, descending_unit=-1)))


if __name__ == "__main__":
    main()
