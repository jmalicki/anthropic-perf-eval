"""An optional engine issue can make a projected feasible calendar impossible to complete."""

import unittest

from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, snapshot
from cpsat_lab.issue_hint import prepare_issue_hint


class IssueHintCases(unittest.TestCase):
    @staticmethod
    def source():
        model = cp_model.CpModel()
        t = model.new_int_var(0, 1, "first")
        u = model.new_int_var(0, 1, "second")
        g = model.new_bool_var("use_second")
        goal = model.new_int_var(1, 2, "makespan")
        first = model.new_fixed_size_interval_var(t, 1, "")
        second = model.new_optional_fixed_size_interval_var(u, 1, g, "")
        model.add_cumulative([first, second], [1, 1], 1)
        model.add_bool_or([g])
        model.add(goal >= t + 1)
        model.add(goal >= u + 1).only_enforce_if(g)
        model.minimize(goal)
        model.add_hint(goal, 2)
        return snapshot(model)

    def test_rejected_completion_preserves_original_hint_and_optimum(self):
        raw = self.source()
        result = prepare_issue_hint(raw, objective_limit=1, projection_budget=0.1, completion_budget=0.1)
        self.assertEqual((result.clocks, result.projection, result.completion), (1, "OPTIMAL", "INFEASIBLE"))
        self.assertEqual(result.model, raw)
        s = cp_model.CpSolver()
        s.parameters.num_workers = 1
        s.parameters.max_deterministic_time = 0.1
        self.assertEqual(s.solve(load_model(pb.CpModelProto.FromString(result.model))), cp_model.OPTIMAL)
        self.assertEqual(s.objective_value, 2)

    def test_completed_hint_changes_only_original_solution_hint(self):
        raw = self.source()
        result = prepare_issue_hint(raw, objective_limit=2, projection_budget=0.1, completion_budget=0.1)
        self.assertEqual((result.projection, result.completion), ("OPTIMAL", "OPTIMAL"))
        original, offered = map(pb.CpModelProto.FromString, (raw, result.model))
        self.assertEqual(list(offered.solution_hint.vars), list(range(len(original.variables))))
        self.assertEqual(offered.solution_hint.values[-1], 2)
        for model in (original, offered):
            model.ClearField("solution_hint")
        self.assertEqual(original, offered)

    def test_invalid_budget_rejected_before_read(self):
        for b in [0, -1, float("inf"), float("nan")]:
            with self.assertRaises(ValueError):
                prepare_issue_hint(None, objective_limit=1, projection_budget=b, completion_budget=1)
