"""Check projections and row references on a two-provider delivery schedule."""

import unittest

from ortools.sat.python import cp_model

from cpsat_lab import factor_choice_readiness
from cpsat_lab._model import load_model, snapshot


def service():
    model = cp_model.CpModel()
    closed = model.new_bool_var("first_unavailable")
    backup = model.new_bool_var("second_selected")
    model.add_exactly_one(~closed, backup)
    dispatch = [model.new_int_var(0, 1, f"dispatch_{i}") for i in range(2)]
    receive = [model.new_int_var(0, 3, f"receive_{i}") for i in range(4)]
    for reader in receive:
        model.add(reader >= dispatch[0] + 1).only_enforce_if(~closed)
        model.add(dispatch[1] - reader <= -2).only_enforce_if(backup)
    # The reference to this interval must stay valid across the rewrite.
    box = model.new_fixed_size_interval_var(receive[0], 1, "handling")
    model.add_cumulative([box], [1], 1)
    for variable, value in ((closed, 0), (backup, 0), (dispatch[0], 1)):
        model.add_hint(variable, value)
    return model


def projected(model, count):
    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_workers = 1
    variables = [model.get_int_var_from_proto_index(i) for i in range(count)]

    class Assignments(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.rows = set()

        def on_solution_callback(self):
            self.rows.add(tuple(self.value(v) for v in variables))

    assignments = Assignments()
    assert solver.solve(model, assignments) == cp_model.OPTIMAL
    return assignments.rows


class ReadinessCases(unittest.TestCase):
    def test_all_original_assignments_and_interval_indices(self):
        source = service()
        captured = snapshot(source)
        count = len(source.proto.variables)
        expected = projected(source, count)
        self.assertTrue(any(row[0] for row in expected))
        self.assertTrue(any(not row[0] for row in expected))
        for equality in (True, False):
            proto, groups = factor_choice_readiness(captured, equality=equality)
            self.assertEqual([(len(g.guards), len(g.readers), g.saving) for g in groups], [(2, 4, 2)])
            self.assertEqual(proto.solution_hint.values[-1], 2)
            self.assertEqual(len(proto.constraints), len(source.proto.constraints))
            self.assertEqual(proto.constraints[-1].cumulative.intervals[0], len(proto.constraints) - 2)
            self.assertEqual(projected(load_model(proto), count), expected)
        self.assertEqual(snapshot(source), captured)

    def test_conditional_or_incomplete_choice_is_left_alone(self):
        source = service()
        from ortools.sat import cp_model_pb2

        proto = cp_model_pb2.CpModelProto.FromString(snapshot(source))
        proto.constraints[0].Clear()
        original = snapshot(proto)
        transformed, groups = factor_choice_readiness(proto)
        self.assertEqual(groups, ())
        self.assertEqual(snapshot(transformed), original)

    def test_never_invent_a_missing_arm_or_lag(self):
        from ortools.sat import cp_model_pb2

        proto = cp_model_pb2.CpModelProto.FromString(snapshot(service()))
        proto.constraints[2].Clear()
        proto.constraints[4].linear.domain[1] = -3
        transformed, groups = factor_choice_readiness(proto)
        # The remaining two complete, equal-fanout readers have zero row savings.
        self.assertFalse(groups)
        self.assertEqual(snapshot(transformed), snapshot(proto))


if __name__ == "__main__":
    unittest.main()
