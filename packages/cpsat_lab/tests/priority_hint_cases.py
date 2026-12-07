"""Completion keeps the original source semantics across partial clock projections."""

import unittest
from itertools import pairwise
from unittest.mock import patch

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import prepare_priority_hint
from cpsat_lab._model import snapshot


class PriorityHintCases(unittest.TestCase):
    def test_projects_scalar_auxiliaries_and_preserves_optimizer(self):
        m = cp_model.CpModel()
        first, relay, last, end = [m.new_int_var(0, 20, name) for name in ("first", "relay", "last", "end")]
        first_alias = m.new_int_var(0, 20, "first_alias")
        intervals = [m.new_fixed_size_interval_var(v, 1, "") for v in (first, last)]
        resource = m.add_cumulative(intervals, [1, 1], 1)
        m.add(first_alias == first)
        m.add(relay >= first_alias + 2)
        m.add_max_equality(last, [relay + 1])
        m.add_max_equality(end, [first + 1, last + 1])
        m.minimize(end)
        m.add_hint(last, 8)
        m.add_hint(end, 9)
        original = snapshot(m)
        prepared = prepare_priority_hint(m, cumulatives=[resource.index], completion_budget=0.02)
        self.assertEqual(prepared.assignment, (0, 2, 3, 4, 0))
        self.assertEqual(prepared.report["proposals"]["hint"], 4)
        self.assertEqual(prepared.report["incumbent"], 4)
        self.assertEqual(snapshot(m), original)
        before, after = map(cp_model_pb2.CpModelProto.FromString, (original, prepared.model))
        self.assertEqual(list(after.solution_hint.values), [0, 2, 3, 4, 0])
        for proto in (before, after):
            proto.ClearField("solution_hint")
        self.assertEqual(before, after)

    def test_negative_literal_changes_completion_membership_only(self):
        m = cp_model.CpModel()
        normal = m.new_bool_var("normal")
        first = m.new_int_var(0, 10, "first")
        alt = m.new_int_var(3, 10, "alternate")
        end = m.new_int_var(0, 11, "end")
        normal_interval = m.new_optional_fixed_size_interval_var(first, 1, normal, "")
        alt_interval = m.new_optional_fixed_size_interval_var(alt, 1, ~normal, "")
        resource = m.add_cumulative([normal_interval, alt_interval], [1, 1], 1)
        m.add(end >= first + 1).only_enforce_if(normal)
        m.add(end >= alt + 1).only_enforce_if(~normal)
        m.minimize(end)
        m.add_hint(normal, 1)
        m.add_hint(first, 0)
        m.add_hint(alt, 9)
        m.add_hint(end, 1)
        original = snapshot(m)
        prepared = prepare_priority_hint(
            m, cumulatives=[resource.index], assume=[(~normal).index], completion_budget=0.02
        )
        self.assertEqual(prepared.report["issue_clocks"], 1)
        self.assertEqual(prepared.report["incumbent"], 4)
        self.assertEqual((prepared.assignment[normal.index], prepared.assignment[alt.index]), (0, 3))
        before, after = map(cp_model_pb2.CpModelProto.FromString, (original, prepared.model))
        for proto in (before, after):
            proto.ClearField("solution_hint")
        self.assertEqual(before, after)

    def test_rejects_incomplete_model_calendar_and_returns_original_bytes(self):
        m = cp_model.CpModel()
        clock = m.new_int_var(0, 10, "clock")
        end = m.new_int_var(0, 12, "end")
        interval = m.new_fixed_size_interval_var(clock, 1, "")
        resource = m.add_cumulative([interval], [1], 1)
        m.add(end >= 7)
        m.minimize(end)
        original = snapshot(m)
        prepared = prepare_priority_hint(original, cumulatives=[resource.index], completion_budget=0.02)
        self.assertEqual(prepared.report["status"], "INFEASIBLE")
        self.assertEqual(prepared.assignment, ())
        self.assertEqual(prepared.model, original)

    def test_cyclic_projection_is_a_nonmutating_skip(self):
        m = cp_model.CpModel()
        first, second, end = [m.new_int_var(0, 10, name) for name in ("first", "second", "end")]
        intervals = [m.new_fixed_size_interval_var(v, 1, "") for v in (first, second)]
        resource = m.add_cumulative(intervals, [1, 1], 2)
        m.add(first == second)
        m.add_max_equality(end, [first + 1, second + 1])
        m.minimize(end)
        original = snapshot(m)
        prepared = prepare_priority_hint(original, cumulatives=[resource.index])
        self.assertEqual(prepared.report["status"], "CYCLIC_PROJECTION")
        self.assertEqual(prepared.model, original)

    def test_large_guarded_lags_skip_unrepresentable_dates(self):
        m = cp_model.CpModel()
        clocks = [m.new_int_var(0, 20, f"clock{i}") for i in range(5)]
        intervals = [m.new_fixed_size_interval_var(clock, 1, "") for clock in clocks]
        resource = m.add_cumulative(intervals, [1] * 5, 5)
        guard = m.new_bool_var("guard")
        for before, after in pairwise(clocks):
            m.add(after >= before + (1 << 61)).only_enforce_if(guard)
        # The lag projection uses the hinted branch. The source is feasible
        # with a false guard and every issue at tick zero.
        m.add_hint(guard, 1)
        end = m.new_int_var(0, 21, "end")
        m.add_max_equality(end, [clock + 1 for clock in clocks])
        m.minimize(end)
        original = snapshot(m)
        prepared = prepare_priority_hint(original, cumulatives=[resource.index])
        self.assertEqual(prepared.report["status"], "OUT_OF_DOMAIN")
        self.assertGreater(max(prepared.report["proposals"].values()), (1 << 63) - 1)
        self.assertEqual(prepared.report["completion_deterministic_time"], 0)
        self.assertEqual(prepared.assignment, ())
        self.assertEqual(prepared.model, original)

    def test_sparse_domain_hole_is_rejected_before_completion(self):
        m = cp_model.CpModel()
        first = m.new_constant(0)
        second = m.new_int_var_from_domain(cp_model.Domain.from_values([0, 4]), "second")
        intervals = [m.new_fixed_size_interval_var(clock, 1, "") for clock in (first, second)]
        resource = m.add_cumulative(intervals, [1, 1], 1)
        m.add(second >= first + 1)
        end = m.new_int_var(0, 5, "end")
        m.add_max_equality(end, [second + 1])
        m.minimize(end)
        original = snapshot(m)
        prepared = prepare_priority_hint(original, cumulatives=[resource.index])
        self.assertEqual(prepared.report["status"], "OUT_OF_DOMAIN")
        self.assertEqual(set(prepared.report["proposals"].values()), {2})
        self.assertEqual(prepared.report["completion_deterministic_time"], 0)
        self.assertEqual(prepared.model, original)

    def test_end_cap_below_domain_skips_and_redundant_cap_is_omitted(self):
        for floor, ceiling, status in ((6, 7, "OUT_OF_DOMAIN"), (0, 5, "OPTIMAL"), (0, 4, "OPTIMAL")):
            with self.subTest(floor=floor, ceiling=ceiling):
                m = cp_model.CpModel()
                clock = m.new_constant(4)
                end = m.new_int_var(floor, ceiling, "end")
                interval = m.new_fixed_size_interval_var(clock, 1, "")
                resource = m.add_cumulative([interval], [1], 1)
                m.minimize(end)
                original = snapshot(m)
                with patch.object(cp_model.CpModel, "add", autospec=True, side_effect=cp_model.CpModel.add) as add:
                    prepared = prepare_priority_hint(original, cumulatives=[resource.index])
                self.assertEqual(prepared.report["status"], status)
                self.assertEqual(add.call_count, int(status == "OPTIMAL"))
                if status == "OUT_OF_DOMAIN":
                    self.assertEqual(prepared.model, original)
