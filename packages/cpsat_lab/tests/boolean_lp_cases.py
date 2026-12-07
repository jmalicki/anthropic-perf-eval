"""Test the explicit LP's supported Boolean semantics and exact checks."""

import unittest
from fractions import Fraction
from itertools import product

from ortools.sat.python import cp_model

from cpsat_lab.boolean_lp import (
    build_boolean_lp,
    check_boolean_lp_bound,
    check_boolean_lp_point,
    diagnose_boolean_lp,
    explain_boolean_lp_bound,
)


class BooleanLpCases(unittest.TestCase):
    def test_static_lp_has_a_checked_integrality_gap(self):
        model = cp_model.CpModel()
        a, b, c = [model.new_bool_var(name) for name in "abc"]
        for left, right in ((a, b), (b, c), (a, c)):
            model.add_bool_or(~left, ~right)
        model.maximize(a + b + c + 2)
        lp = build_boolean_lp(model)
        exact_binary = []
        for values in product((0, 1), repeat=3):
            try:
                exact_binary.append(check_boolean_lp_point(lp, values))
            except ValueError:
                self.assertGreater(sum(values), 1)
        self.assertEqual(max(exact_binary), 3)
        self.assertEqual(check_boolean_lp_point(lp, ["1/2"] * 3), Fraction(7, 2))
        self.assertEqual(check_boolean_lp_bound(lp, ["1/2"] * 3), Fraction(7, 2))
        self.assertEqual(check_boolean_lp_bound(lp, [0] * 3), 5)

    def test_signed_enforcement_assumptions_and_minimization(self):
        model = cp_model.CpModel()
        x, y, guard = [model.new_bool_var(name) for name in ("x", "y", "guard")]
        model.add_exactly_one(x, y)
        model.add(2 * x + y >= 2).only_enforce_if(~guard)
        model.add(2 * x + y <= 1).only_enforce_if(guard)
        model.add_bool_and(x, ~y)
        model.add_assumption(~guard)
        model.minimize(x + y - 2)
        lp = build_boolean_lp(model)
        self.assertEqual(check_boolean_lp_point(lp, [1, 0, 0]), -1)
        for point in ([0, 1, 0], [1, 0, 1], [1, 1, 0]):
            with self.assertRaisesRegex(ValueError, "violates LP row"):
                check_boolean_lp_point(lp, point)
        self.assertEqual(check_boolean_lp_bound(lp, [0] * len(lp.rows)), -2)

    def test_box_tight_enforced_row_both_polarities(self):
        for negative in (False, True):
            model = cp_model.CpModel()
            x = model.new_bool_var("x")
            guard = model.new_bool_var("guard")
            model.add(x == 1).only_enforce_if(~guard if negative else guard)
            model.minimize(x)
            lp = build_boolean_lp(model)
            self.assertEqual(check_boolean_lp_point(lp, [0, int(negative)]), 0)
            with self.assertRaisesRegex(ValueError, "violates LP row"):
                check_boolean_lp_point(lp, [0, int(not negative)])
            self.assertEqual(check_boolean_lp_point(lp, ["1/2", "1/2"]), Fraction(1, 2))

    def test_witness_checks_reject_float_out_of_box_and_negative_multipliers(self):
        model = cp_model.CpModel()
        a = model.new_bool_var("a")
        model.add_bool_or(a)
        model.maximize(a)
        lp = build_boolean_lp(model)
        for invalid in ([0.5], ["2"], [], ["1", "1"]):
            with self.assertRaises(ValueError):
                check_boolean_lp_point(lp, invalid)
        with self.assertRaisesRegex(ValueError, "negative multiplier"):
            check_boolean_lp_bound(lp, [-1])

    def test_bound_support_includes_assumptions_and_signed_box_weights(self):
        model = cp_model.CpModel()
        x, y, z = [model.new_bool_var(name) for name in "xyz"]
        model.add(x == y)
        model.add(x + z <= 1)
        model.add_assumption(~z)
        model.minimize(3 * x - y - 2 * z + 1)
        lp = build_boolean_lp(model)
        # Lower side of x == y and the assumption z <= 0 have positive weights.
        proof = explain_boolean_lp_bound(lp, [0, "1/2", 0, 1])
        self.assertEqual(proof.source_sha256, lp.source_sha256)
        self.assertEqual(proof.source_constraints, (0,))
        self.assertEqual(proof.row_weights, ((1, Fraction(1, 2)), (3, 1)))
        self.assertIsNone(lp.rows[3].source_index)
        self.assertEqual(proof.box_weights, ((0, Fraction(-5, 2)), (1, Fraction(1, 2)), (2, 1)))
        self.assertEqual(proof.bound, Fraction(-1, 2))
        self.assertEqual(proof.bound, check_boolean_lp_bound(lp, [0, "1/2", 0, 1]))

    def test_shapes_outside_scope_fail_closed(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 3, "x")
        model.maximize(x)
        with self.assertRaisesRegex(ValueError, "canonical Boolean"):
            build_boolean_lp(model)
        model = cp_model.CpModel()
        a, b, c = [model.new_bool_var(name) for name in "abc"]
        model.add(a == 1).only_enforce_if(b, c)
        model.maximize(a)
        with self.assertRaisesRegex(ValueError, "unsupported Boolean LP constraint"):
            build_boolean_lp(model)
        model = cp_model.CpModel()
        a = model.new_bool_var("a")
        model.maximize(0.25 * a)
        with self.assertRaisesRegex(ValueError, "integer objective"):
            build_boolean_lp(model)

    def test_solver_output_is_replayed_exactly(self):
        model = cp_model.CpModel()
        x, y = [model.new_bool_var(name) for name in "xy"]
        model.add(2 * x + 2 * y <= 3)
        model.maximize(x + y)
        report = diagnose_boolean_lp(model, iteration_limit=100, deterministic_budget=1)
        self.assertEqual(report["exact_point_objective"], "3/2")
        self.assertEqual(report["exact_directional_bound"], "3/2")


if __name__ == "__main__":
    unittest.main()
