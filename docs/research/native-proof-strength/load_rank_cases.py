"""Check LOAD rank indexing and strict/inclusive calendar membership."""

from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from load_rank import main, window_limit


class LoadRankCases(unittest.TestCase):
    def test_six_tick_one_fork_window_and_ten_tick_two_fork_window(self):
        self.assertEqual([window_limit(486, b, 2, 8) for b in (485, 491, 492, 495, 496, 498)], [0, 0, 1, 1, 2, 2])

    def test_invalid_root_budget_leaves_the_output_available(self):
        with TemporaryDirectory() as scratch:
            path = Path(scratch)
            source, output = path / "unused.pb", path / "new-result"
            for budget in ("0", "nan", "inf"):
                with (
                    self.subTest(budget=budget),
                    patch("sys.argv", ["load_rank.py", str(source), str(output), "--root", "--budget", budget]),
                ):
                    with self.assertRaisesRegex(ValueError, "budget must be finite and positive"):
                        main()
                    self.assertFalse(output.exists())

    def test_cdf_and_sorted_rank_with_tied_producers_and_joins(self):
        # Fork j consumes two LOAD slots at each tick 4*j+1 through 4*j+4.
        # Its load dates precede q by at least two and follow p by at least one.
        producers = [0, 0, 4, 5]
        joins = [18, 10, 14, 18]
        for i, (p, q) in enumerate(zip(producers, joins, strict=True)):
            self.assertLessEqual(p + 1, 4 * i + 1)
            self.assertGreaterEqual(q - 2, 4 * i + 4)
        for a, b in product(range(-1, 21), repeat=2):
            signed_count = sum(q <= b for q in joins) - sum(p < a for p in producers)
            self.assertLessEqual(signed_count, window_limit(a, b, 2, 8))
        for i, p in enumerate(sorted(producers)):
            for j, q in enumerate(sorted(joins)):
                if i <= j:
                    self.assertGreaterEqual(q - p, 4 * (j - i + 1) + 2)


if __name__ == "__main__":
    unittest.main()
