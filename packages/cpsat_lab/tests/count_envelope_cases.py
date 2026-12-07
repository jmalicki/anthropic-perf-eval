"""Check the signed count prices against integer and fractional lower hulls."""

import unittest
from fractions import Fraction
from itertools import product

from cpsat_lab import CountBound, count_bound_envelope


class CountEnvelopeCases(unittest.TestCase):
    def test_supports_equal_the_lower_convex_hull(self):
        for floors in product((-2, 0, 3), repeat=4):
            rows = count_bound_envelope(floors)
            for twice in range(7):
                count = Fraction(twice, 2)
                expected = min(
                    ((b - count) * floors[a] + (count - a) * floors[b]) / (b - a)
                    for a in range(4)
                    for b in range(a + 1, 4)
                    if a <= count <= b
                )
                actual = max((row.minimum - row.count_weight * count) / row.objective_weight for row in rows)
                self.assertEqual(actual, expected)

    def test_single_count_and_invalid_floor(self):
        self.assertEqual(count_bound_envelope([5]), (CountBound(1, 0, 5),))
        for invalid in ([], [1, None], [1, 2.5]):
            with self.assertRaises(ValueError):
                count_bound_envelope(invalid)
