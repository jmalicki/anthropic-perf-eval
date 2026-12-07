"""Test exact optional-window screening on a signed source difference graph."""

import unittest
from hashlib import sha256

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import snapshot
from cpsat_lab.optional_lags import OptionalWindow
from cpsat_lab.window_screen import screen_optional_windows


def window(model, before, after):
    return OptionalWindow(before, after, 12, (), sha256(snapshot(model)).hexdigest())


class OptionalWindowScreenCases(unittest.TestCase):
    def test_negative_upper_side_completes_path_through_zero_cycle(self):
        model = cp_model.CpModel()
        a, b, c, d, e = [model.new_int_var(0, 10, name) for name in "abcde"]
        model.add(b - a >= 2)
        model.add(b == c)
        model.add(c - d <= 1)
        model.add(e - d >= 2)
        query = (window(model, a.index, e.index), window(model, a.index, d.index))
        # These dates deliberately lie outside the raw domains. They satisfy
        # every unconditional source difference, including the negative arc.
        potential = [100, 102, 102, 101, 103]
        original = snapshot(model)
        screened = screen_optional_windows(model, windows=query, potential=potential)
        self.assertEqual(screened.path_only, query[:1])
        self.assertEqual(screened.survives, query[1:])
        self.assertEqual(screened.source_negative_arcs, 1)
        self.assertEqual(snapshot(model), original)
        relaxed = screen_optional_windows(model, windows=query, potential=potential, minimum_lag=1)
        self.assertEqual(relaxed.path_only, query)

    def test_raw_domains_and_guarded_rows_are_classified_separately(self):
        model = cp_model.CpModel()
        a = model.new_int_var(0, 1, "a")
        b = model.new_int_var(4, 8, "b")
        c = model.new_int_var(0, 12, "c")
        d = model.new_int_var(6, 12, "d")
        g = model.new_bool_var("g")
        model.add(d - a >= 3)
        model.add(c - a >= 5).only_enforce_if(g)
        both, raw, remains = (
            window(model, a.index, d.index),
            window(model, a.index, b.index),
            window(model, a.index, c.index),
        )
        result = screen_optional_windows(model, windows=(both, raw, remains), potential=[0, 0, 0, 3, 1])
        self.assertEqual(result.path_and_domain, (both,))
        self.assertEqual(result.domain_only, (raw,))
        self.assertEqual(result.survives, (remains,))

    def test_graph_and_threshold_use_same_potential_snapshot(self):
        class ChangingPotential(list):
            reads = 0

            def __getitem__(self, index):
                self.reads += 1
                if self.reads == 5:
                    self[1] = 3
                return super().__getitem__(index)

        model = cp_model.CpModel()
        a, b = [model.new_int_var(0, 4, name) for name in "ab"]
        model.add(b - a >= 0)
        query = (window(model, a.index, b.index),)
        screened = screen_optional_windows(model, windows=query, potential=ChangingPotential([0, 0]))
        self.assertEqual(screened.survives, query)

    def test_rejects_invalid_potential_and_indices(self):
        model = cp_model.CpModel()
        a, b = [model.new_int_var(0, 5, name) for name in "ab"]
        model.add_linear_constraint(b - a, 1, 2)
        query = (window(model, a.index, b.index),)
        for point, error in (
            ([0], "coordinate per source"),
            ([0, True], "must be integers"),
            ([0, 0], "violates source difference"),
            ([0, 3], "violates source difference"),
        ):
            with self.subTest(point=point), self.assertRaisesRegex(ValueError, error):
                screen_optional_windows(model, windows=query, potential=point)
        for bad in (window(model, -1, 0), window(model, 0, 2), window(model, False, 1)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid original clock index"):
                screen_optional_windows(model, windows=(bad,), potential=[0, 1])
        proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        proto.constraints[0].linear.vars[0] = 9
        with self.assertRaisesRegex(ValueError, "invalid original clock index"):
            screen_optional_windows(proto, windows=[window(proto, a.index, b.index)], potential=[0, 1])

    def test_ordinary_indices_cannot_be_reused_across_sources(self):
        model = cp_model.CpModel()
        a, b = [model.new_int_var(0, 5, name) for name in "ab"]
        query = (window(model, a.index, b.index),)
        model.add(b - a >= 1)
        with self.assertRaisesRegex(ValueError, "different source model"):
            screen_optional_windows(model, windows=query, potential=[0, 1])


if __name__ == "__main__":
    unittest.main()
