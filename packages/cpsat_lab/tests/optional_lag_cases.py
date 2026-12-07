"""Check signed capacity windows against every assignment of a small model."""

import itertools
import unittest

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import find_optional_windows
from cpsat_lab._model import snapshot


def fixture(capacity=1, foreign_guard=False):
    model = cp_model.CpModel()
    start = model.new_int_var(0, 0, "start")
    end = model.new_int_var(1, 4, "end")
    a, b, extra = [model.new_bool_var(name) for name in ("a", "b", "extra")]
    times = [model.new_int_var(0, 3, name) for name in ("first", "second")]
    intervals = []
    for i, (guard, t) in enumerate(zip((a, ~b), times, strict=True)):
        intervals.append(model.new_optional_fixed_size_interval_var(t, 1, guard, ""))
        model.add(t >= start + 1).only_enforce_if(guard)
        mid = model.new_int_var(1, 4, "")
        model.add(mid >= t + 1).only_enforce_if(guard)
        row = model.add(end >= mid)
        if i and foreign_guard:
            row.only_enforce_if(extra)
        # Deliberate zero-lag cycle in deadline reachability.
        alias = model.new_int_var(1, 4, "")
        model.add(alias == mid)
    cumulative = model.add_cumulative(intervals, [1, 1], capacity)
    return model, cumulative.index, start.index, end.index, (a.index, ~b.index)


class OptionalLagCases(unittest.TestCase):
    def test_signed_window_and_entailed_bound(self):
        model, resource, start, end, literals = fixture()
        original = str(model.proto)
        windows = find_optional_windows(model, cumulative=resource)
        self.assertEqual(str(model.proto), original)
        (window,) = (w for w in windows if (w.before, w.after) == (start, end))
        (pair,) = window.pairs()
        self.assertEqual(pair.literals, tuple(sorted(literals)))
        paths = [group[0] for group in pair.paths]
        self.assertEqual(len({p.interval for p in paths}), 2)
        self.assertTrue(all(len(p.release_rows) == 1 and len(p.deadline_rows) == 2 for p in paths))
        modes_seen = set()
        for a, b, t, u, finish in itertools.product(range(2), range(2), range(4), range(4), range(1, 5)):
            present = (a, 1 - b)
            active = [date for date, on in zip((t, u), present, strict=True) if on]
            if any(date < 1 or date >= finish for date in active) or len(set(active)) != len(active):
                continue
            modes_seen.add((a, b))
            if finish <= 2:
                self.assertLessEqual(sum(present), window.capacity)
            if all(present):
                self.assertGreaterEqual(finish, 3)
        self.assertEqual(len(modes_seen), 4)

    def test_insufficient_demand_and_foreign_guards(self):
        for capacity, foreign in ((2, False), (1, True)):
            model, resource, start, end, _ = fixture(capacity, foreign)
            windows = find_optional_windows(model, cumulative=resource)
            self.assertFalse(any((w.before, w.after) == (start, end) for w in windows))

    def test_guarded_empty_domain_is_not_a_precedence_edge(self):
        model, resource, start, end, literals = fixture()
        proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        row = proto.constraints.add(enforcement_literal=[literals[0]]).linear
        row.vars.extend((start, end))
        row.coeffs.extend((1, -1))
        windows = find_optional_windows(proto, cumulative=resource)
        self.assertTrue(any((w.before, w.after) == (start, end) for w in windows))

    def test_interval_with_a_separate_end_expression_is_skipped(self):
        model, resource, start, end, _ = fixture()
        proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        interval = proto.constraints[proto.constraints[resource].cumulative.intervals[0]].interval
        interval.end.vars[0] = end
        windows = find_optional_windows(proto, cumulative=resource)
        self.assertFalse(any((w.before, w.after) == (start, end) for w in windows))

    def test_complementary_alternatives(self):
        m = cp_model.CpModel()
        u, v, t = (m.new_int_var(0, 3, "") for _ in range(3))
        a = m.new_bool_var("")
        m.add(t >= u + 1)
        m.add(v >= t + 1)
        intervals = [m.new_optional_fixed_size_interval_var(t, 1, lit, "") for lit in (a, ~a)]
        r = m.add_cumulative(intervals, [1, 1], 1)
        self.assertEqual(find_optional_windows(m, cumulative=r.index), [])


if __name__ == "__main__":
    unittest.main()
