"""Independent replay tests for source-native resource lag certificates."""

import unittest
from itertools import product
from unittest.mock import patch

from ortools.sat.python import cp_model

from cpsat_lab import ResourceLagStep, discover_resource_lags, replay_resource_lags, resource_lag_bound
from cpsat_lab.resource_lags import _best_window


def append_resource(model, starts, capacity):
    intervals = [model.new_fixed_size_interval_var(start, 1, f"issue-{i}") for i, start in enumerate(starts)]
    resource = model.add_cumulative(intervals, [1] * len(intervals), capacity)
    return resource.index, tuple(interval.index for interval in intervals)


def two_engine_workload():
    model = cp_model.CpModel()
    a, b, c, u, v, w, x = (model.new_int_var(0, 99, name) for name in "abcuvwx")
    for job in (u, v):
        model.add(job >= a + 2)
        model.add(b >= job + 3)
    for job in (w, x):
        model.add(job >= b + 1)
        model.add(c >= job + 2)
    first, _ = append_resource(model, (u, v), 1)
    second, _ = append_resource(model, (w, x), 1)
    return model, (a.index, b.index, c.index), (first, second)


class ResourceLagCases(unittest.TestCase):
    def test_replay_only_counts_known_optional_members_and_guards(self):
        model = cp_model.CpModel()
        first, last, u, v, w, other = (model.new_int_var(0, 99, name) for name in "fluvwo")
        present = model.new_bool_var("present")
        separate = model.new_bool_var("separate")
        for job in (u, v):
            model.add(job >= first + 2)
            model.add(last >= job + 3)
        model.add(w >= first + 2).only_enforce_if([present, ~separate])
        model.add(last >= w + 3).only_enforce_if(present)
        base = [model.new_fixed_size_interval_var(job, 1, f"issue-{i}") for i, job in enumerate((u, v))]
        optional = model.new_optional_fixed_size_interval_var(w, 1, present, "optional")
        unsupported = model.new_fixed_size_interval_var(other, 2, "unsupported")
        resource = model.add_cumulative([*base, optional, unsupported], [1, 1, 1, 1], 1)
        proof = ResourceLagStep(first.index, last.index, resource.index, 7, release=2, tail=3)
        with patch.object(cp_model.CpSolver, "solve", side_effect=AssertionError("replay tried to solve")):
            (witness,) = replay_resource_lags(model, guards=(present.index, ~separate.index), steps=[proof])
            self.assertEqual(witness.jobs, (*(interval.index for interval in base), optional.index))
            self.assertEqual(witness.proved_lag, 7)
            for guards in ((), (present.index,), (~present.index, ~separate.index)):
                with self.assertRaisesRegex(ValueError, "only 6 is proved"):
                    replay_resource_lags(model, guards=guards, steps=[proof])
        with self.assertRaisesRegex(ValueError, "contradictory conjunction"):
            replay_resource_lags(model, guards=(present.index, ~present.index), steps=[proof])

    def test_checked_step_can_supply_a_path_to_a_later_resource(self):
        model = cp_model.CpModel()
        a, b, c, u, v, w, x = (model.new_int_var(0, 99, name) for name in "abcuvwx")
        for job in (u, v):
            model.add(job - a >= 2)
            model.add(job - b <= -3)  # Use the upper side of the source difference.
        model.add_max_equality(w, [b + 1, 0])
        model.add(x >= b + 1)
        for job in (w, x):
            model.add(c >= job + 2)
        r1, jobs1 = append_resource(model, (u, v), 1)
        r2, jobs2 = append_resource(model, (w, x), 1)
        first = ResourceLagStep(a.index, b.index, r1, 6)
        second = ResourceLagStep(a.index, c.index, r2, 10, release=7, tail=2)
        x1, x2 = replay_resource_lags(model, steps=[first, second])
        self.assertEqual((x1.proved_lag, x1.jobs, x2.proved_lag, x2.jobs), (6, jobs1, 10, jobs2))
        with self.assertRaisesRegex(ValueError, "no supported mandatory jobs"):
            replay_resource_lags(model, steps=[second, first])

    def test_zero_and_offset_issues_use_domain_unary_and_max_edges(self):
        model = cp_model.CpModel()
        u = model.new_int_var(2, 99, "domain-release")
        v = model.new_int_var(0, 99, "unary-release")
        t = model.new_int_var(0, 99, "terminal")
        model.add(v >= 4)
        model.add_max_equality(t, [u + 5, v + 3, 3])
        resource, jobs = append_resource(model, (u + 2, v, 4), 2)
        (witness,) = replay_resource_lags(model, steps=[ResourceLagStep(-1, t.index, resource, 8, 4, 3)])
        self.assertEqual((witness.proved_lag, witness.jobs), (8, jobs))
        # The lag of eight is also sufficient with all original rows: u=2,
        # v=5 gives starts 4,5,4 and max(7,8,3)=8.
        with self.assertRaisesRegex(ValueError, "only 8 is proved"):
            replay_resource_lags(model, steps=[ResourceLagStep(-1, t.index, resource, 9)])

    def test_positive_cycle_fails_instead_of_using_an_inconsistent_path(self):
        model = cp_model.CpModel()
        a = model.new_int_var(0, 99, "a")
        b = model.new_int_var(0, 99, "b")
        active = model.new_bool_var("active")
        model.add(a >= b + 1).only_enforce_if(active)
        model.add(b >= a).only_enforce_if(active)
        resource, _ = append_resource(model, (a,), 1)
        with self.assertRaisesRegex(ValueError, "positive cycle"):
            replay_resource_lags(model, guards=(active.index,), steps=[ResourceLagStep(a.index, b.index, resource, 1)])

    def test_ignores_an_impossible_linear_row_until_its_guard_is_known(self):
        model = cp_model.CpModel()
        job = model.new_int_var(0, 99, "job")
        active = model.new_bool_var("active")
        invalid = model.add(job >= 10).only_enforce_if(active)
        model.proto.constraints[invalid.index].linear.domain.clear()
        resource, _ = append_resource(model, (job,), 1)
        step = ResourceLagStep(-1, job.index, resource, 0)
        self.assertEqual(replay_resource_lags(model, steps=[step])[0].proved_lag, 0)
        with self.assertRaisesRegex(ValueError, "linear row contradicts"):
            replay_resource_lags(model, guards=(active.index,), steps=[step])

    def test_window_choice_matches_exhaustive_thresholds(self):
        for coordinates in product(product(range(-1, 2), repeat=2), repeat=3):
            jobs = dict(enumerate(coordinates))
            for cap in (1, 2, 3):
                scores = [
                    release + tail + (count - 1) // cap
                    for release, tail in product(range(-1, 2), repeat=2)
                    if (count := sum(r >= release and t >= tail for r, t in coordinates))
                ]
                release, tail = _best_window(jobs, cap)
                count = sum(r >= release and t >= tail for r, t in coordinates)
                self.assertEqual(release + tail + (count - 1) // cap, max(scores))

    def test_discovery_composes_two_resources_beyond_a_tight_raw_path_bound(self):
        model, (a, b, c), (first, second) = two_engine_workload()
        before = str(model.proto)
        with patch.object(cp_model.CpSolver, "solve", side_effect=AssertionError("discovery tried to solve")):
            result = discover_resource_lags(model, anchor_pairs=[(a, b), (a, c)], resource_rows=[first, second])
            direct = discover_resource_lags(model, anchor_pairs=[(a, c)], resource_rows=[second])
        # Without cumulative capacity, the tight path is 2+3+1+2=8:
        # a=0, u=v=2, b=5, w=x=6, c=8. The single second resource
        # adds one tick, and composing both adds two.
        self.assertEqual(direct.steps[-1].minimum_lag, 9)
        self.assertTrue(result.converged)
        self.assertEqual(result.passes, 2)
        self.assertEqual(result.resource_checks, 8)
        self.assertEqual(result.steps, (ResourceLagStep(a, b, first, 6, 2, 3), ResourceLagStep(a, c, second, 10, 7, 2)))
        self.assertEqual([w.proved_lag for w in replay_resource_lags(model, steps=result.steps)], [6, 10])
        self.assertEqual(str(model.proto), before)

    def test_terminal_bound_propagates_checked_steps_through_a_plain_dependency(self):
        model, (a, b, c), resources = two_engine_workload()
        end = model.new_int_var(0, 120, "delivery")
        late = model.new_bool_var("late")
        model.add(end >= model.get_int_var_from_proto_index(c) + 4).only_enforce_if(late)
        proof = discover_resource_lags(model, anchor_pairs=[(a, b), (a, c)], resource_rows=resources)
        claim = {"before": a, "after": end.index, "guards": [late.index]}
        self.assertEqual(resource_lag_bound(model, **claim), (12, ()))
        bound, witnesses = resource_lag_bound(model, **claim, steps=proof.steps)
        self.assertEqual(bound, 14)
        self.assertEqual([w.step for w in witnesses], list(proof.steps))
        self.assertLess(resource_lag_bound(model, before=a, after=end.index, steps=proof.steps)[0], 14)
        with self.assertRaisesRegex(ValueError, "distinct source endpoints"):
            resource_lag_bound(model, before=a, after=a)
        with self.assertRaisesRegex(ValueError, "only"):
            resource_lag_bound(model, **claim, steps=[ResourceLagStep(a, b, resources[0], 90)])

    def test_discovery_limits_return_replayable_prefixes(self):
        model, (a, b, c), resources = two_engine_workload()
        for options, passes, checks, bounds in (
            ({"max_passes": 1}, 1, 4, [6, 10]),
            ({"max_resource_checks": 1}, 0, 1, [6]),
            ({"max_resource_checks": 4}, 1, 4, [6, 10]),
        ):
            result = discover_resource_lags(model, anchor_pairs=[(a, b), (a, c)], resource_rows=resources, **options)
            self.assertFalse(result.converged)
            self.assertEqual((result.passes, result.resource_checks), (passes, checks))
            self.assertEqual([w.proved_lag for w in replay_resource_lags(model, steps=result.steps)], bounds)

    def test_discovery_refuses_positive_cycles_from_new_resource_steps(self):
        model, (a, b, _), (first, _) = two_engine_workload()
        model.add(model.get_int_var_from_proto_index(b) - model.get_int_var_from_proto_index(a) <= 5)
        with self.assertRaisesRegex(ValueError, "resource lag.*positive cycle"):
            discover_resource_lags(model, anchor_pairs=[(a, b)], resource_rows=[first])

    def test_discovery_rejects_empty_source_domains(self):
        model = cp_model.CpModel()
        job = model.new_int_var(0, 99, "job")
        resource, _ = append_resource(model, [job], 1)
        model.proto.variables[job.index].domain.clear()
        with self.assertRaisesRegex(ValueError, "domain"):
            discover_resource_lags(model, anchor_pairs=[(-1, job.index)], resource_rows=[resource])
