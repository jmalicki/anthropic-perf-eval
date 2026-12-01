"""Word-level identity and constructor credit for overlapping affine pairs."""
import pytest
import z3

from solver.count_bounds.affine_constant_views import initialize, saved_constructor


def test_swapping_lanes_preserves_the_join_for_arbitrary_words():
    x, a, b, c, d = z3.BitVecs("x a b c d", 32)
    odd = z3.Bool("odd")
    first, second = x * a + b, x * c + d
    left = x * z3.If(odd, c, a) + z3.If(odd, d, b)
    right = x * z3.If(odd, a, c) + z3.If(odd, b, d)
    for parity in (False, True):
        solver = z3.Solver()
        solver.add(z3.simplify(z3.substitute((first ^ second) != (left ^ right),
                                              (odd, z3.BoolVal(parity)))))
        assert solver.check() == z3.unsat
    # A noncommutative consumer cannot inherit the same pair.
    solver = z3.Solver()
    solver.add(odd, x == 0, b == 1, d == 3, first - second != left - right)
    assert solver.check() == z3.sat


def test_shared_constructor_reads_only_prior_bundles():
    from problem import SLOT_LIMITS
    # The literal 37 is initially unavailable. One LOAD and no FLOW do
    # not allow same-cycle ALU copies even with two free ALU issue slots.
    occupied = {"load": [["const", 10, 11]] * (SLOT_LIMITS["load"] - 1),
                "flow": [["add_imm", 11, 0, 13]]}
    # Bundle lengths consume capacity; destinations are distinct.
    assert initialize([occupied.copy()], {37: [20, 21]}, 20) == ("INFEASIBLE", None)
    status, work = initialize([occupied.copy(), {}], {37: [20, 21]}, 20)
    assert status == "OPTIMAL" and sum(work.values()) == 2


def test_saved_constructor_requires_ready_word_and_exact_lane_value():
    with pytest.raises(ValueError, match="literal"):
        saved_constructor([{}], {37: [20]}, 20, [[("load", ["const", 20, 36])]])
    with pytest.raises(ValueError, match="unavailable"):
        saved_constructor([{}], {37: [20, 21]}, 20,
                          [[("load", ["const", 20, 37]), ("alu", ["+", 21, 0, 20])]])
