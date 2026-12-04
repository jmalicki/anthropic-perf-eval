"""Check exact signed and guarded combinations of original linear constraints."""

import json
import unittest
from hashlib import sha256

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import LinearRowSide, add_linear_aggregation
from cpsat_lab._model import load_model, snapshot


def feasible_assignments(proto):
    class Collect(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.assignments = set()

        def on_solution_callback(self):
            self.assignments.add(tuple(self.response_proto.solution))

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    solver.parameters.enumerate_all_solutions = True
    output = Collect()
    status = solver.solve(load_model(proto), output)
    if status not in (cp_model.OPTIMAL, cp_model.INFEASIBLE):
        raise AssertionError(f"assignment enumeration incomplete: {solver.status_name(status)}")
    return output.assignments


class LinearAggregationCases(unittest.TestCase):
    def test_rounding_cancellation_and_guarded_holey_domains(self):
        model = cp_model.CpModel()
        x = model.new_int_var_from_domain(cp_model.Domain.from_intervals([[-2, -1], [1, 4]]), "x")
        y = model.new_int_var(-1, 3, "y")
        a, b, unused = [model.new_bool_var(name) for name in ("a", "b", "unused")]
        model.add_linear_expression_in_domain(
            2 * x + 2 * y, cp_model.Domain.from_intervals([[5, 6], [9, 10]])
        ).only_enforce_if(a)
        model.add(y <= 1).only_enforce_if(~b)
        model.add(x >= 4).only_enforce_if(unused)
        model.add_hint(a, 0)
        model.add_hint(b, 1)
        original = snapshot(model)
        source = cp_model_pb2.CpModelProto.FromString(original)
        result = add_linear_aggregation(
            model, sides=[LinearRowSide(0, "lower"), LinearRowSide(1, "upper", 2), LinearRowSide(2, "lower", 0)]
        )
        report = json.loads(json.dumps(result.report))
        self.assertEqual(report["source_sha256"], sha256(original).hexdigest())
        self.assertEqual(
            report["premises"],
            [
                {"row": 0, "side": "lower", "weight": 1, "bound": 5, "guards": [a.index]},
                {"row": 1, "side": "upper", "weight": 2, "bound": 1, "guards": [~b.index]},
            ],
        )
        self.assertEqual(report["weighted_sum"], {"terms": [[x.index, 2]], "lower_bound": 3})
        self.assertEqual(report["divisor"], 2)
        self.assertEqual(report["derived"], {"terms": [[x.index, 1]], "lower_bound": 2, "constraint_index": 3})
        row = result.model.constraints[3]
        self.assertEqual(list(row.enforcement_literal), sorted([a.index, ~b.index]))
        self.assertEqual(list(row.linear.domain), [2, cp_model.INT_MAX])
        self.assertEqual(feasible_assignments(result.model), feasible_assignments(source))
        result.model.constraints.pop()
        self.assertEqual(result.model.SerializeToString(deterministic=True), original)
        self.assertEqual(snapshot(model), original)

    def test_negative_lower_rounding_and_exact_wide_intermediates(self):
        model = cp_model.CpModel()
        x = model.new_int_var(-3, 3, "x")
        y = model.new_int_var(-3, 3, "y")
        model.add(3 * x + y >= -1)
        model.add(y <= 1)
        weight = 1 << 70
        result = add_linear_aggregation(
            model, sides=[LinearRowSide(0, "lower", weight), LinearRowSide(1, "upper", weight)]
        )
        self.assertEqual(result.report["weighted_sum"], {"terms": [[x.index, 3 * weight]], "lower_bound": -2 * weight})
        self.assertEqual(result.report["divisor"], 3 * weight)
        self.assertEqual(result.report["derived"]["lower_bound"], 0)
        self.assertEqual(list(result.model.constraints[-1].linear.coeffs), [1])

    def test_disabled_assumption_preserves_guard_and_objective(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 4, "x")
        gate = model.new_bool_var("gate")
        model.add(x >= 3).only_enforce_if(gate)
        model.add(x <= 4).only_enforce_if(gate)
        model.add_assumption(~gate)
        model.minimize(x)
        model.add_hint(x, 0)
        model.add_hint(gate, 0)
        initial = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        result = add_linear_aggregation(initial, sides=[LinearRowSide(0, "lower"), LinearRowSide(1, "upper", 0)])
        self.assertEqual(list(result.model.constraints[-1].enforcement_literal), [gate.index])
        self.assertEqual(result.model.objective, initial.objective)
        self.assertEqual(result.model.solution_hint, initial.solution_hint)
        self.assertEqual(result.model.assumptions, initial.assumptions)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = 1
        self.assertEqual(solver.solve(load_model(result.model)), cp_model.OPTIMAL)
        self.assertEqual(solver.objective_value, 0)
        self.assertEqual(len(initial.constraints), 2)

    def test_complete_cancellation_can_imply_a_guarded_contradiction(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 3, "x")
        gate = model.new_bool_var("gate")
        model.add(x >= 2).only_enforce_if(gate)
        model.add(x <= 1).only_enforce_if(gate)
        result = add_linear_aggregation(model, sides=[LinearRowSide(0, "lower"), LinearRowSide(1, "upper")])
        self.assertEqual(result.report["derived"]["terms"], [])
        self.assertEqual(result.report["derived"]["lower_bound"], 1)
        self.assertEqual(feasible_assignments(result.model), {(x, 0) for x in range(4)})

    def test_rejects_unsupported_sides_guards_and_overflow(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 8, "x")
        y = model.new_int_var(0, 8, "y")
        gate = model.new_bool_var("gate")
        model.add(x >= 1).only_enforce_if(gate)
        model.add(y >= 1).only_enforce_if(~gate)
        model.add_bool_or(gate)
        model.add(y <= 2)
        for sides, error in (
            ([], "positive-weight"),
            ([LinearRowSide(0, "lower", 0)], "positive-weight"),
            ([LinearRowSide(99, "lower")], "original constraint index"),
            ([LinearRowSide(0, "invalid")], "side must"),
            ([LinearRowSide(0, "lower", -1)], "nonnegative integer"),
            ([LinearRowSide(0, "lower", True)], "nonnegative integer"),
            ([LinearRowSide(0, "upper")], "finite upper bound"),
            ([LinearRowSide(3, "lower")], "finite lower bound"),
            ([LinearRowSide(2, "lower")], "must be linear"),
            ([LinearRowSide(0, "lower"), LinearRowSide(1, "lower")], "contradictory"),
            ([LinearRowSide(0, "lower", 1 << 64), LinearRowSide(3, "upper")], "64-bit range"),
            ([LinearRowSide(0, "lower", 1 << 61), LinearRowSide(3, "upper")], "(?i)overflow"),
        ):
            with self.subTest(sides=sides), self.assertRaisesRegex(ValueError, error):
                add_linear_aggregation(model, sides=sides)


if __name__ == "__main__":
    unittest.main()
