"""Project fixed and open unit-resource alternatives to their visible clocks."""

import itertools
import unittest

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import UnitAlternative, build_unit_alternatives
from cpsat_lab._model import snapshot


class UnitAlternativeCases(unittest.TestCase):
    def setUp(self):
        self.capacity = {"service": 1, "inspection": 1}
        # A shop either uses one service bay for three jobs or inspects
        # in parallel with service, with an explicit same-tick handoff.
        self.arms = (
            UnitAlternative(("service", "service", "service"), ((0, 2, 1),), (0, 1, 2)),
            UnitAlternative(("service", "inspection", "service"), ((0, 1, 0), (1, 0, 0), (1, 2, 1)), (1, 1, 3)),
        )

    def test_exhaustive_projection_including_inactive_slower_arm(self):
        def reference(arm, start, end):
            return (
                max(start) < end
                and all(start[b] >= start[a] + lag for a, b, lag in arm.lags)
                and all(
                    sum(t == tick and r == resource for t, r in zip(start, arm.resources, strict=True)) <= cap
                    for resource, cap in self.capacity.items()
                    for tick in range(end)
                )
            )

        for separate, windows in itertools.product((False, True), repeat=2):
            built = build_unit_alternatives(
                self.arms, self.capacity, separate_blocks=separate, precedence_domains=windows
            )
            self.assertEqual(built.horizon, 4)
            self.assertEqual(built.common_floor, 2)

            class Collect(cp_model.CpSolverSolutionCallback):
                def __init__(self, choice):
                    super().__init__()
                    self.choice = choice
                    self.projection = set()

                def on_solution_callback(self):
                    active = next(i for i, var in enumerate(self.choice.selected) if self.boolean_value(var))
                    self.projection.add(
                        (active, self.value(self.choice.end), tuple(map(self.value, self.choice.starts[active])))
                    )

            expected = {
                (i, end, start)
                for i, arm in enumerate(self.arms)
                for end in range(1, built.horizon + 1)
                for start in itertools.product(range(end), repeat=3)
                if reference(arm, start, end)
            }
            built.model.clear_objective()
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.enumerate_all_solutions = True
            results = Collect(built)
            self.assertEqual(solver.solve(built.model, results), cp_model.OPTIMAL)
            self.assertEqual(results.projection, expected)

    def test_matched_open_and_forced_objectives(self):
        for separate, forced in itertools.product((False, True), (None, 0, 1)):
            with self.subTest(separate=separate, forced=forced):
                built = build_unit_alternatives(self.arms, self.capacity, separate_blocks=separate, forced=forced)
                self.assertEqual(built.model.validate(), "")
                solver = cp_model.CpSolver()
                solver.parameters.num_workers = 1
                solver.parameters.random_seed = 0
                solver.parameters.max_deterministic_time = 0.02
                self.assertEqual(solver.solve(built.model), cp_model.OPTIMAL)
                target = 3 if forced == 0 else 2
                self.assertEqual(solver.value(built.end), target)
                self.assertEqual(solver.best_objective_bound, target)
                self.assertEqual(solver.boolean_value(built.selected[0]), forced == 0)

    def test_domain_ablation_has_identical_rows_objective_and_hints(self):
        for separate in (False, True):
            enabled, disabled = [
                cp_model_pb2.CpModelProto.FromString(
                    snapshot(
                        build_unit_alternatives(
                            self.arms, self.capacity, separate_blocks=separate, precedence_domains=domains
                        ).model
                    )
                )
                for domains in (True, False)
            ]
            self.assertEqual(len(enabled.variables), len(disabled.variables))
            self.assertNotEqual(enabled, disabled)
            for tight, open_ in zip(enabled.variables, disabled.variables, strict=True):
                tight.domain[:] = open_.domain
            self.assertEqual(enabled, disabled)

    def test_refuses_incomplete_or_physically_invalid_witness(self):
        cases = (
            (UnitAlternative(("service",), (), ()), "complete"),
            (UnitAlternative(("plan",), (), (0,)), "known resource"),
            (UnitAlternative(("service", "service"), (), (0, 0)), "resource capacity"),
            (UnitAlternative(("service", "inspection"), ((0, 1, 1),), (0, 0)), "precedence"),
            (UnitAlternative(("inspection",), ((0, 1, 0),), (0,)), "in-range"),
        )
        for alternative, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                build_unit_alternatives((*self.arms, alternative), self.capacity, forced=0)
