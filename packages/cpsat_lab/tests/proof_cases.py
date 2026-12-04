"""Standalone checks for paired deterministic proof effort."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from random import Random

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import compare_proof_effort
from examples.service_capacity import build


def weighted_independent_set(offset=6):
    rng = Random(6161)
    model = cp_model.CpModel()
    choices = [model.new_bool_var(f"x_{i}") for i in range(65)]
    for i, choice in enumerate(choices):
        for other in choices[:i]:
            if rng.random() < 0.5:
                model.add_at_most_one(choice, other)
    weight = sum(rng.randrange(2, 20) * choice for choice in choices)
    model.maximize(weight + offset)
    return model


class ProofCases(unittest.TestCase):
    def test_counters_match_public_solver_response_for_both_arms(self):
        models = (weighted_independent_set(), build(expose_capacity=True))
        result = compare_proof_effort(*models, deterministic_budget=0.02)
        fields = {
            "binary_propagations": "num_binary_propagations",
            "integer_propagations": "num_integer_propagations",
            "lp_iterations": "num_lp_iterations",
            "restarts": "num_restarts",
        }
        for arm, model in zip(("baseline", "candidate"), models):
            solver = cp_model.CpSolver()
            for key, value in result["parameters"].items():
                setattr(solver.parameters, key, value)
            solver.solve(model)
            for name, response_field in fields.items():
                with self.subTest(arm=arm, counter=name):
                    self.assertEqual(result[arm][name], getattr(solver.response_proto, response_field))
                    self.assertGreaterEqual(result[arm][name], 0)

    def test_seed_validation_and_forwarding(self):
        model = build(expose_capacity=True)
        for seed in (0, 1, -(2**31), 2**31 - 1):
            with self.subTest(seed=seed):
                result = compare_proof_effort(model, model, deterministic_budget=1, random_seed=seed)
                self.assertEqual(result["parameters"]["random_seed"], seed)
        for seed in (True, 1.0, "1", None, -(2**31) - 1, 2**31):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                compare_proof_effort(model, model, random_seed=seed)

    def test_preserves_optimization_models_and_measures_deterministically(self):
        baseline = build(expose_capacity=False)
        candidate = build(expose_capacity=True)
        baseline.add_hint(baseline.get_int_var_from_proto_index(len(baseline.proto.variables) - 1), 1)
        before = str(baseline.proto), str(candidate.proto)

        result = compare_proof_effort(baseline, candidate, deterministic_budget=1)

        self.assertEqual(result, compare_proof_effort(baseline, candidate, deterministic_budget=1))
        self.assertEqual(before, (str(baseline.proto), str(candidate.proto)))
        self.assertEqual(result["objective_sense"], "maximize")
        self.assertEqual(result["deterministic_budget_per_arm"], 1)
        self.assertEqual(result["parameters"]["num_workers"], 1)
        self.assertEqual(result["parameters"]["random_seed"], 0)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertNotEqual(result["baseline"]["sha256"], result["candidate"]["sha256"])
        for arm in ("baseline", "candidate"):
            self.assertEqual(result[arm]["status"], "OPTIMAL")
            self.assertEqual(result[arm]["objective_kind"], "integer")
            self.assertIsNone(result[arm]["objective_scaling_exact"])
            self.assertEqual(result[arm]["incumbent"], 2)
            self.assertEqual(result[arm]["best_objective_bound"], 2)
            self.assertGreaterEqual(result[arm]["deterministic_time"], 0)
            self.assertGreaterEqual(result[arm]["branches"], 0)
            self.assertGreaterEqual(result[arm]["conflicts"], 0)
            self.assertNotIn("wall_time", result[arm])

    def test_preserves_restricted_objective_and_reads_all_snapshot_types(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 4, "x")
        model.minimize(x + 3)
        proto = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
        proto.objective.domain.extend([2, 3])
        model.proto.objective.domain.extend([2, 3])
        data = proto.SerializeToString(deterministic=True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pb"
            path.write_bytes(data)
            result = compare_proof_effort(path, data, deterministic_budget=1)
        self.assertEqual(result, compare_proof_effort(proto, model, deterministic_budget=1))
        self.assertEqual(result["objective_sense"], "minimize")
        self.assertEqual(result["baseline"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(result["baseline"]["status"], "OPTIMAL")
        self.assertEqual(result["baseline"]["incumbent"], 5)
        self.assertEqual(result["baseline"]["best_objective_bound"], 5)

    def test_floating_point_objective_in_original_units(self):
        model = cp_model.CpModel()
        x = model.new_int_var(-2, 4, "x")
        model.maximize(x * -0.25 + 0.125)
        result = compare_proof_effort(model, model, deterministic_budget=1)
        self.assertEqual(result["objective_sense"], "maximize")
        self.assertEqual(result["baseline"]["status"], "OPTIMAL")
        self.assertEqual(result["baseline"]["incumbent"], 0.625)
        self.assertEqual(result["baseline"]["best_objective_bound"], 0.625)
        self.assertEqual(result["baseline"]["objective_kind"], "floating_point")
        self.assertIs(result["baseline"]["objective_scaling_exact"], True)

    def test_inexact_floating_point_objective_can_have_an_open_gap_at_optimal_status(self):
        model = cp_model.CpModel()
        x = model.new_bool_var("x")
        y = model.new_bool_var("y")
        small_coefficient = 1.23456789e-7
        model.minimize(x - small_coefficient * y)

        arm = compare_proof_effort(model, model, deterministic_budget=1)["baseline"]

        self.assertEqual(arm["status"], "OPTIMAL")
        self.assertEqual(arm["objective_kind"], "floating_point")
        self.assertIs(arm["objective_scaling_exact"], False)
        self.assertEqual(arm["incumbent"], 0)
        self.assertAlmostEqual(arm["best_objective_bound"], -small_coefficient, places=15)
        self.assertLess(arm["best_objective_bound"], arm["incumbent"])

    def test_feasibility_and_infeasible_reports_have_no_objective_values(self):
        feasible = cp_model.CpModel()
        infeasible = feasible.clone()
        infeasible.add_bool_or([])
        result = compare_proof_effort(feasible, infeasible, deterministic_budget=1)
        self.assertEqual(result["objective_sense"], "feasibility")
        self.assertEqual(result["baseline"]["status"], "OPTIMAL")
        self.assertEqual(result["candidate"]["status"], "INFEASIBLE")
        for arm in ("baseline", "candidate"):
            self.assertEqual(result[arm]["objective_kind"], "none")
            self.assertIsNone(result[arm]["objective_scaling_exact"])
            self.assertIsNone(result[arm]["incumbent"])
            self.assertIsNone(result[arm]["best_objective_bound"])

        infeasible.minimize(1)
        result = compare_proof_effort(infeasible, infeasible, deterministic_budget=1)
        self.assertEqual(result["baseline"]["status"], "INFEASIBLE")
        self.assertIsNone(result["baseline"]["incumbent"])
        self.assertIsNone(result["baseline"]["best_objective_bound"])

    def test_budget_limited_objective_reports_only_observed_values(self):
        model = weighted_independent_set()
        early = compare_proof_effort(model, model, deterministic_budget=1e-12)["baseline"]
        self.assertEqual(early["status"], "UNKNOWN")
        self.assertIsNone(early["incumbent"])
        self.assertIsNone(early["best_objective_bound"])

        bounded = compare_proof_effort(model, model, deterministic_budget=0.003)["baseline"]
        self.assertEqual(bounded["status"], "UNKNOWN")
        self.assertIsNone(bounded["incumbent"])
        self.assertGreaterEqual(bounded["best_objective_bound"], 6)

        # Translating the objective by the observed bound makes zero a real upper bound.
        shifted = weighted_independent_set(offset=6 - int(bounded["best_objective_bound"]))
        observed_zero = compare_proof_effort(shifted, shifted, deterministic_budget=0.003)["baseline"]
        self.assertEqual(observed_zero["status"], "UNKNOWN")
        self.assertIsNone(observed_zero["incumbent"])
        self.assertEqual(observed_zero["best_objective_bound"], 0)

        feasible = compare_proof_effort(model, model, deterministic_budget=0.02)["baseline"]
        self.assertEqual(feasible["status"], "FEASIBLE")
        self.assertLessEqual(feasible["incumbent"], feasible["best_objective_bound"])

    def test_rejects_mismatched_modes_and_invalid_inputs(self):
        feasibility = cp_model.CpModel()
        maximize = build(expose_capacity=False)
        minimize = maximize.clone()
        minimize.minimize(minimize.get_int_var_from_proto_index(len(minimize.proto.variables) - 1))
        for other in (feasibility, minimize):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "objective sense"):
                compare_proof_effort(maximize, other)

        invalid = cp_model.CpModel()
        invalid.new_int_var(2, 1, "x")
        with self.assertRaisesRegex(ValueError, "candidate:"):
            compare_proof_effort(feasibility, invalid)
        with self.assertRaisesRegex(ValueError, "baseline:"):
            compare_proof_effort(b"invalid protobuf", feasibility)
        for budget in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(budget=budget), self.assertRaisesRegex(ValueError, "finite and positive"):
                compare_proof_effort(maximize, maximize, deterministic_budget=budget)


if __name__ == "__main__":
    unittest.main()
