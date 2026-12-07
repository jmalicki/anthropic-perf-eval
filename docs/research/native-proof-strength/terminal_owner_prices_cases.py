"""Verify exact pricing for a 32-owner, two-date capacity projection."""

from functools import cache
from itertools import combinations_with_replacement
from math import comb
import unittest

MODES = ((0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2))
PRICES = ((0, 0), (1, 0), (2, 0), (1, 1), (2, 1), (3, 1))
FINAL_CHOICES = (
    (),
    *((i,) for i in range(len(MODES))),
    *combinations_with_replacement(range(len(MODES)), 2),
)


def histograms(owners, modes):
    if modes == 1:
        yield (owners,)
        return
    for first_count in range(owners + 1):
        for rest in histograms(owners - first_count, modes - 1):
            yield (first_count, *rest)


def lifted_bounds(histogram):
    """Evaluate the five lifted price rows and the unconditional cap of eight."""
    total = sum((u + v) * count for (u, v), count in zip(MODES, histogram, strict=True))
    short = sum(histogram[3:])
    at_least_two = histogram[2] + histogram[4] + histogram[5]
    all_three = histogram[5]
    short_only = histogram[3]
    return (
        total,
        2 + at_least_two + all_three + short_only,
        4 + short,
        4 + at_least_two + all_three,
        6 + all_three,
        8,
    )


def native_bounds(histogram):
    """Evaluate the native rows in the source bit and conjunction counts."""
    total = sum((u + v) * count for (u, v), count in zip(MODES, histogram, strict=True))
    short = sum(histogram[3:])
    both_long = histogram[2] + histogram[5]
    all_shifted = histogram[0]
    all_unshifted = histogram[5]
    return (
        total,
        2 + short + both_long,
        4 + short,
        4 + total - sum(histogram) + all_shifted,
        6 + all_unshifted,
        8,
    )


@cache
def primal_capacity(histogram):
    """Enumerate final owners and fill penultimate slots from other short owners."""
    short = sum(histogram[3:])
    best = 0
    for final in FINAL_CHOICES:
        if any(final.count(mode) > histogram[mode] for mode in set(final)):
            continue
        final_award = sum(sum(MODES[mode]) for mode in final)
        short_used_by_final = sum(MODES[mode][0] for mode in final)
        best = max(best, final_award + min(2, short - short_used_by_final))
    return best


class TerminalOwnerPriceCases(unittest.TestCase):
    def test_lifted_rows_use_exact_per_owner_prices(self):
        # The price and lifted bounds are affine in histogram counts. Zero and
        # every unit histogram suffice to check the constant and coefficients.
        empty = (0,) * len(MODES)
        for histogram in (empty, *histograms(1, len(MODES))):
            expected = tuple(
                2 * final_price
                + 2 * penultimate_price
                + sum(
                    count * max(0, u + v - final_price, u - penultimate_price)
                    for (u, v), count in zip(MODES, histogram, strict=True)
                )
                for final_price, penultimate_price in PRICES
            )
            self.assertEqual(lifted_bounds(histogram), expected, histogram)
            self.assertEqual(native_bounds(histogram), expected, histogram)

    def test_all_histograms_match_the_distinct_owner_maximum(self):
        owners = 32
        checked = 0
        unique_minimum = set()
        for histogram in histograms(owners, len(MODES)):
            bounds = lifted_bounds(histogram)
            upper = min(bounds)
            # Every feasible assignment uses at most four owners. Capping the
            # counts for the primal cache leaves all assignments attainable.
            primal = primal_capacity(tuple(min(count, 4) for count in histogram))
            if upper != primal:
                self.fail(f"histogram {histogram} gives price bounds {bounds} and primal capacity {primal}")
            if bounds.count(upper) == 1:
                unique_minimum.add(PRICES[bounds.index(upper)])
            checked += 1

        self.assertEqual(checked, comb(owners + len(MODES) - 1, len(MODES) - 1))
        # Each row is strictly better than all the others on some histogram.
        self.assertEqual(unique_minimum, set(PRICES))


if __name__ == "__main__":
    unittest.main()
