"""Check objective equality and schedulability over a sparse domain."""

import gzip
import json
import unittest
from pathlib import Path

from cpsat_lab._model import load_model
from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from threshold_objective import encode, linear, makespan_index, solve


def source():
    model = cp_model.CpModel()
    makespan = model.new_int_var_from_domain(cp_model.Domain.from_intervals([[-3, -2], [0, 4], [7, 10]]), "makespan")
    start = model.new_int_var(-4, 7, "start")
    model.add(start + 1 <= makespan)
    model.minimize(makespan)
    model.add_hint(makespan, 4)
    model.add_hint(start, 3)
    return text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())


class ThresholdObjectiveCases(unittest.TestCase):
    def test_each_original_value_preserves_feasibility_and_objective(self):
        original = source()
        model = cp_model_pb2.CpModelProto()
        model.CopyFrom(original)
        guards = encode(model, -1, 4)
        self.assertEqual(list(guards), [-1, 0, 1, 2, 3])
        self.assertEqual(model.variables[:2], original.variables[:2])
        self.assertEqual(model.constraints[:1], original.constraints[:1])
        for value in range(-3, 11):
            with self.subTest(value=value):
                pinned = cp_model_pb2.CpModelProto()
                pinned.CopyFrom(model)
                linear(pinned, "force_makespan", 0, value, value)
                if value == 7:
                    linear(pinned, "force_witness_start", 1, 3, 3)
                result = solve(pinned, clock=0, deterministic_budget=1, core=False)
                if value in (-1, 5, 6):
                    self.assertEqual(result["status"], "INFEASIBLE")
                else:
                    self.assertEqual(result["status"], "OPTIMAL")
                    self.assertEqual(result["objective"], value)
                    self.assertEqual(result["bound"], value)

    def test_complete_hint_includes_derived_terms_and_guard_values(self):
        model = source()
        guards = encode(model, -1, 6)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = 1
        solver.parameters.fix_variables_to_their_hinted_value = True
        self.assertEqual(solver.solve(load_model(model)), cp_model.OPTIMAL)
        self.assertEqual(solver.objective_value, 4)
        self.assertEqual(solver.response_proto.solution[1], 3)
        for horizon, literal in guards.items():
            self.assertEqual(not solver.response_proto.solution[~literal], 4 <= horizon)

    def test_default_and_core_solve_with_and_without_residuals(self):
        for lower, upper in ((-3, 10), (-3, 4), (-1, 10), (-1, 4)):
            for core in (False, True):
                with self.subTest(lower=lower, upper=upper, core=core):
                    model = source()
                    encode(model, lower, upper)
                    result = solve(model, clock=0, deterministic_budget=1, core=core)
                    self.assertEqual((result["status"], result["objective"], result["bound"]), ("OPTIMAL", -3, -3))

    def test_replays_the_archived_reduced_scheduler_witness(self):
        archive = Path(__file__).resolve().parents[1] / "cpsat-lab-reduced"
        model = cp_model_pb2.CpModelProto.FromString(gzip.decompress((archive / "native-model.pb.gz").read_bytes()))
        assignment = json.loads(gzip.decompress((archive / "native-97.solution.json.gz").read_bytes()))
        clock = makespan_index(model)
        self.assertEqual(assignment[clock], 97)
        self.assertEqual(len(model.variables), len(assignment))
        encode(model, 95, 98)
        for index, value in enumerate(assignment):
            linear(model, "pin_original_witness", index, value, value)
        result = solve(model, clock=clock, deterministic_budget=1, core=False)
        self.assertEqual((result["status"], result["objective"], result["makespan"]), ("OPTIMAL", 97, 97))

    def test_objective_must_be_unrestricted_and_band_inside_hull(self):
        for lower, upper in ((-4, 5), (0, 11), (4, 4), (5, 4)):
            with self.subTest(lower=lower, upper=upper), self.assertRaisesRegex(ValueError, "domain hull"):
                encode(source(), lower, upper)
        model = source()
        model.objective.domain.extend([0, 4])
        with self.assertRaisesRegex(ValueError, "unrestricted"):
            encode(model, 0, 4)


if __name__ == "__main__":
    unittest.main()
