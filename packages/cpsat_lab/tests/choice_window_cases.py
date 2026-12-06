"""Constructive-disjunction timing windows on small, independently enumerable calendars."""

import itertools
import unittest

from ortools.sat.python import cp_model

from cpsat_lab import choice_window_bound
from cpsat_lab._model import snapshot


class ChoiceWindowCases(unittest.TestCase):
    def fixture(self):
        model = cp_model.CpModel()
        end = model.new_int_var(0, 12, "finished")
        jobs = [model.new_int_var(0, 9, f"job{i}") for i in range(3)]
        ready = model.new_int_var(2, 2, "ready")
        a, b = [model.new_bool_var(name) for name in ("a", "b")]
        route = model.add_exactly_one(~a, b)
        intervals = [model.new_fixed_size_interval_var(c, 1, "") for c in jobs]
        optional = model.new_optional_fixed_size_interval_var(jobs[0], 1, a, "extra")
        resource = model.add_cumulative([*intervals, optional], [1] * 4, 2)
        for c in jobs:
            model.add(c >= ready + 1).only_enforce_if([~a, ~b])
            model.add(c >= ready + 3).only_enforce_if(b)
            model.add(end >= c + 4).only_enforce_if(~a)
            model.add(end >= c + 2).only_enforce_if(b)
        return model, end.index, resource.index, route.index

    def test_weaker_arm_per_endpoint_and_optional_member(self):
        model, end, resource, route = self.fixture()
        unchanged = snapshot(model)
        proof = choice_window_bound(model, end=end, cumulative=resource, exactly_one=[route])
        self.assertEqual(snapshot(model), unchanged)
        self.assertEqual(
            (proof["release"], proof["finish_lag"], proof["count"], proof["window_floor"], proof["end_floor"]),
            (3, 2, 3, 6, 8),
        )
        self.assertEqual(proof["cases"], 2)
        feasible = []
        for late, agenda in itertools.product((False, True), itertools.product(range(10), repeat=3)):
            occupied = (*agenda, agenda[0]) if late else agenda
            if min(agenda) >= (5 if late else 3) and max(occupied.count(t) for t in occupied) <= 2:
                feasible.append(max(agenda) + (2 if late else 4))
        self.assertTrue(feasible)
        self.assertEqual(proof["end_floor"], min(feasible))
        self.assertLess(proof["unconditioned_window_floor"], proof["end_floor"])

    def test_rejects_wrong_choice_row_and_resource(self):
        model, end, resource, route = self.fixture()
        with self.assertRaisesRegex(ValueError, "exactly-one"):
            choice_window_bound(model, end=end, cumulative=resource, exactly_one=[resource])
        with self.assertRaisesRegex(ValueError, "cumulative"):
            choice_window_bound(model, end=end, cumulative=route)

    def test_infeasible_arm_and_shared_issue_clock(self):
        model = cp_model.CpModel()
        c = model.new_int_var(0, 8, "clock")
        end = model.new_int_var(0, 10, "end")
        ready = model.new_int_var(0, 0, "ready")
        a, b = [model.new_bool_var(x) for x in "ab"]
        group = model.add_exactly_one(a, b)
        model.add(c >= ready + 9).only_enforce_if(a)
        model.add(c >= ready + 4).only_enforce_if(b)
        model.add(end >= c + 1)
        members = [model.new_fixed_size_interval_var(c, 1, "") for _ in range(2)]
        resource = model.add_cumulative(members, [1, 1], 2)
        proof = choice_window_bound(model, end=end.index, cumulative=resource.index, exactly_one=[group.index])
        self.assertEqual((proof["count"], proof["end_floor"]), (2, 5))
