"""Enumerate the original finite domains to verify projected temporal implications."""

import unittest
from itertools import product

from ortools.sat import cp_model_pb2 as pb

from cpsat_lab import ClockLag, project_bounded_lags


def instance(residual_domain, coeffs, limits, guards=()):
    model = pb.CpModelProto()
    for name, domain in (("before", [-3, 3]), ("after", [-3, 3]), ("r", residual_domain), ("g", [0, 1])):
        model.variables.add(name=name, domain=domain)
    row = model.constraints.add(enforcement_literal=guards).linear
    row.vars.extend(range(len(coeffs)))
    row.coeffs.extend(coeffs)
    row.domain.extend(limits)
    return model


def enabled(literals, values):
    return all(values[lit if lit >= 0 else ~lit] == (lit >= 0) for lit in literals)


class ClockLagCases(unittest.TestCase):
    def test_binary_offset_in_both_directions_preserves_original_guards(self):
        model = instance([0, 1], [-1, 1, -1], [1, 2], [~3])
        self.assertEqual(
            project_bounded_lags(model, clocks=[0, 1]),
            [
                ClockLag(0, 0, 1, 1, (~3,)),
                ClockLag(0, 1, 0, -3, (~3,)),
                ClockLag(0, 0, 1, 2, (~3, 2)),
                ClockLag(0, 1, 0, -2, (~3, ~2)),
            ],
        )

    def test_derived_lags_are_entailed(self):
        for args in (
            ([0, 1], [-1, 1, -2], [1, 2, 4, 5], [3]),
            ([0, 1], [1, -1, 3], [-3, 4], [~2]),
            ([-2, -1, 2, 2], [-1, 1, -2, 3], [-4, 5], []),
        ):
            model = instance(*args)
            raw = model.SerializeToString()
            lags = project_bounded_lags(model, clocks=(0, 1))
            self.assertTrue(lags)
            self.assertEqual(model.SerializeToString(), raw)
            row = model.constraints[0]
            domains = [
                [v for a, b in zip(var.domain[::2], var.domain[1::2]) for v in range(a, b + 1)]
                for var in model.variables
            ]
            for values in product(*domains):
                lhs = sum(values[i] * c for i, c in zip(row.linear.vars, row.linear.coeffs))
                if enabled(row.enforcement_literal, values) and not any(
                    a <= lhs <= b for a, b in zip(row.linear.domain[::2], row.linear.domain[1::2])
                ):
                    continue
                for lag in lags:
                    if enabled(lag.guards, values):
                        self.assertGreaterEqual(values[lag.after] - values[lag.before], lag.minimum_delay)

    def test_original_guard_fixes_residual_and_clock_indices_are_checked(self):
        model = instance([0, 1], [-1, 1, -1], [1, (1 << 63) - 1], [2])
        self.assertEqual(project_bounded_lags(model, clocks=[0, 1]), [ClockLag(0, 0, 1, 2, (2,))])
        self.assertEqual(project_bounded_lags(model, clocks=[0]), [])
        with self.assertRaises(ValueError):
            project_bounded_lags(model, clocks=[-1, 1])
