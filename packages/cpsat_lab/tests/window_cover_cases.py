"""Check the projection and source audit for an implied unit-window row."""

import unittest

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import add_unit_window_cover
from cpsat_lab._model import load_model, snapshot


class WindowCoverCases(unittest.TestCase):
    def test_every_feasible_assignment_has_one_auxiliary_extension(self):
        original = cp_model.CpModel()
        a = original.new_int_var(-1, 2, "a")
        b = original.new_int_var(-1, 2, "b")
        disabled = original.new_bool_var("disabled")
        blocked = original.new_bool_var("blocked")
        selected = original.new_bool_var("selected")
        intervals = [
            original.new_fixed_size_interval_var(a, 1, "required"),
            original.new_optional_fixed_size_interval_var(1 - b, 1, ~disabled, "either_side"),
            original.new_optional_fixed_size_interval_var(1, 1, ~blocked, "inside"),
            original.new_optional_fixed_size_interval_var(-1, 1, selected, "outside"),
        ]
        # The selected subset can share its resource with unrelated interval forms.
        long_interval = original.new_fixed_size_interval_var(2, 2, "unselected")
        cumulative = original.add_cumulative([*intervals, long_interval], [1] * 5, 1).with_name("unit_issue")
        original.minimize(a)
        original.add_hint(a, -1)
        source = snapshot(original)
        original_proto = cp_model_pb2.CpModelProto.FromString(source)
        indices = [interval.index for interval in intervals]
        cut = add_unit_window_cover(original, cumulative=cumulative.index, intervals=indices, window=(0, 2))
        self.assertEqual(source, snapshot(original))
        self.assertEqual(cut.model.variables[: len(original_proto.variables)], original_proto.variables)
        self.assertEqual(cut.model.constraints[: len(original_proto.constraints)], original_proto.constraints)
        self.assertEqual(cut.model.objective, original_proto.objective)
        self.assertEqual(cut.model.solution_hint, original_proto.solution_hint)
        self.assertEqual(cut.report["window_capacity"], 2)
        self.assertEqual(cut.report["new_variables"], 2)
        self.assertEqual(cut.report["new_constraints"], 6)
        self.assertEqual(cut.report["contributions"][indices[2]], -blocked.index - 1)
        self.assertIs(cut.report["contributions"][indices[3]], False)

        def enumerate_assignments(model, contributions=None):
            model = model.clone()
            model.clear_objective()
            test_case = self

            class Capture(cp_model.CpSolverSolutionCallback):
                def __init__(self):
                    super().__init__()
                    self.projections = []

                def on_solution_callback(self):
                    assignment = tuple(self.value(model.get_int_var_from_proto_index(i)) for i in range(5))
                    self.projections.append(assignment)
                    if contributions:
                        a_time, b_clock, off, obstacle, _ = assignment
                        expected = [0 <= a_time < 2, not off and 0 <= 1 - b_clock < 2, not obstacle, False]
                        test_case.assertEqual([value(self, contributions[i]) for i in indices], expected)

            def value(callback, literal):
                if type(literal) is bool:
                    return literal
                index = literal if literal >= 0 else -literal - 1
                bit = callback.value(model.get_bool_var_from_proto_index(index))
                return bool(bit if literal >= 0 else 1 - bit)

            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.max_deterministic_time = 1
            solver.parameters.enumerate_all_solutions = True
            observer = Capture()
            self.assertEqual(solver.solve(model, observer), cp_model.OPTIMAL)
            return observer.projections

        before = enumerate_assignments(original)
        after = enumerate_assignments(load_model(cut.model), cut.report["contributions"])
        self.assertGreater(len(before), 10)
        self.assertCountEqual(before, after)

    def test_fails_closed_for_unsupported_or_unverified_members(self):
        original = cp_model.CpModel()
        start = original.new_int_var(0, 3, "start")
        end = original.new_int_var(1, 4, "end")
        cap = original.new_int_var(1, 2, "capacity")
        mode = original.new_bool_var("guard")
        one = original.new_fixed_size_interval_var(start, 1, "one")
        two = original.new_fixed_size_interval_var(start, 1, "two")
        foreign = original.new_fixed_size_interval_var(start, 1, "foreign")
        nonunit = original.new_fixed_size_interval_var(start, 2, "overlap")
        unverified = original.new_interval_var(start, 1, end, "explicit_end")
        rows = [
            (original.add_cumulative([one, two], [1, 1], 1), [one, foreign], "absent"),
            (original.add_cumulative([one, two], [1, 1], 1), [one, one], "distinct"),
            (original.add_cumulative([one, two], [1, 1], cap), [one, two], "constant cumulative capacity"),
            (original.add_cumulative([one, two], [1, cap], 1), [one, two], "constant demand one"),
            (original.add_cumulative([one, two], [1, 2], 1), [one, two], "constant demand one"),
            (original.add_cumulative([one, nonunit], [1, 1], 1), [one, nonunit], "size one"),
            (original.add_cumulative([one, unverified], [1, 1], 1), [one, unverified], "structurally equal"),
            (original.add_cumulative([one, two], [1, 1], 1).only_enforce_if(mode), [one, two], "unguarded"),
        ]
        for row, members, detail in rows:
            with self.subTest(detail=detail), self.assertRaisesRegex(ValueError, detail):
                add_unit_window_cover(
                    original,
                    cumulative=row.index,
                    intervals=[member.index for member in members],
                    window=(1, 2),
                )
