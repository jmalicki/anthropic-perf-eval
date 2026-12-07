from itertools import permutations
import random

import pytest

from solver.count_bounds.record_field import MASK, AffineField, affine_field


def test_singular_strides_and_duplicate_rows():
    assert affine_field([]) is None
    assert affine_field([(4, 13), (4, 13)]) == AffineField(0, 13)
    assert affine_field([(4, 13), (4, 14)]) is None
    assert affine_field([(0, 0), (2, 1)]) is None
    assert affine_field([(0, 0), (2, 2), (4, 8)]) is None
    rows = [(0xFFFFFFF8, 0xFFFFFFF0), (4, 8), (10, 20), (0, 0)]
    for order in permutations(rows):
        assert affine_field(order) == AffineField(2, 0)


def test_complete_congruence_solver_agrees_with_bit_vectors():
    z3 = pytest.importorskip("z3")
    rng = random.Random(2605)
    for i in range(72):
        scale, offset, origin = [rng.getrandbits(32) for _ in range(3)]
        # Exercise odd, even, highly singular and wrapping strides.
        xs = [(origin + (rng.getrandbits(32) << (i % 32))) & MASK for _ in range(5)]
        ys = [(x * scale + offset) & MASK for x in xs]
        if i % 3:
            ys[-1] ^= 1 << (i % 32)
        rows = list(zip(xs, ys, strict=True))
        fit = affine_field(rows)
        m, b = z3.BitVecs("m b", 32)
        solver = z3.Solver()
        solver.add(*(m * x + b == y for x, y in rows))
        assert solver.check() == (z3.sat if fit else z3.unsat)
        if fit:
            assert [fit(x) for x in xs] == ys


def test_native_five_word_pitch_recovers_both_headers():
    for header in (7, 8):
        rows = [(header + 2047 + 80 + 5 * r, header - 1 + 504 - 16 * r) for r in range(32)]
        fit = affine_field(rows)
        assert fit.scale == 0x33333330
        assert all(fit(x) == y for x, y in rows)
    # Same low five address bits with different low five field bits exclude
    # every single modular multiply-add for this unmodified physical layout.
    assert affine_field([(2054, 414), (2214, 334)]) is None
