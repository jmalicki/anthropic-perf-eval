"""Single-value feasibility diagnostics on small, independently checkable models."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import compare_models
from cpsat_lab.witness import probe_value
from examples.service_capacity import build


class WitnessCases(unittest.TestCase):
    def test_surviving_value_is_proved_infeasible(self):
        baseline, candidate = build(expose_capacity=False), build(expose_capacity=True)
        comparison = compare_models(baseline, candidate, project="served", retain_domains=True)
        self.assertEqual(comparison.domains["baseline"]["reported_domains"]["served"]["served"], [0, 4])
        result = probe_value(baseline, "served", 3)
        self.assertEqual((result["status"], result["outcome"], result["witness"]), ("INFEASIBLE", "infeasible", None))

    def test_projected_witness_and_original_snapshot(self):
        model = build(expose_capacity=False)
        accepted = model.get_bool_var_from_proto_index(
            next(i for i, var in enumerate(model.proto.variables) if var.name == "accepted_0")
        )
        model.add_hint(accepted, 0)
        original = str(model.proto)
        proto = text_format.Parse(original, cp_model_pb2.CpModelProto())
        data = proto.SerializeToString(deterministic=True)
        fix, upper = {"accepted_0": 1}, {"served": 2}
        patterns = [r"accepted_\d+", r"assigned_\d+_\d+"]
        report = probe_value(model, "served", 2, project=patterns, fix=fix, upper=upper)
        self.assertEqual(report["outcome"], "feasible")
        self.assertEqual(report["fixes"], {"accepted_0": 1, "served": 2})
        self.assertEqual(report["upper"], upper)
        self.assertEqual(report["projections"], patterns)
        self.assertEqual(report["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(str(model.proto), original)
        self.assertEqual(fix, {"accepted_0": 1})
        self.assertEqual(json.loads(json.dumps(report)), report)

        witness = report["witness"]
        self.assertEqual(witness["accepted_0"], 1)
        self.assertEqual(witness["served"], 2)
        self.assertEqual(sum(witness[f"accepted_{job}"] for job in range(4)), witness["served"])
        for job in range(4):
            self.assertEqual(sum(witness[f"assigned_{job}_{team}"] for team in range(2)), witness[f"accepted_{job}"])
        for team in range(2):
            self.assertLessEqual(2 * sum(witness[f"assigned_{job}_{team}"] for job in range(4)), 3)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "model.pb"
            path.write_bytes(data)
            for source in (proto, data, path):
                with self.subTest(source_type=type(source)):
                    replay = probe_value(source, "served", 2, fix=witness, upper=report["upper"])
                    self.assertEqual(replay["sha256"], report["sha256"])
                    self.assertEqual(replay["witness"], witness)

    def test_tiny_budget_leaves_feasible_value_unresolved(self):
        model = build(expose_capacity=False)
        probe = {"fix": {"accepted_0": 1}, "upper": {"served": 2}}
        result = probe_value(model, "served", 2, **probe, deterministic_budget=1e-12)
        self.assertEqual((result["status"], result["outcome"], result["witness"]), ("UNKNOWN", "unknown", None))
        self.assertEqual(probe_value(model, "served", 2, **probe)["outcome"], "feasible")

    def test_upper_is_inclusive_and_appears_in_witness(self):
        model = cp_model.CpModel()
        x = model.new_int_var(0, 2, "x")
        y = model.new_int_var(0, 2, "y")
        model.add(y == x + 1)
        result = probe_value(model, "x", 0, upper={"y": 1})
        self.assertEqual(result["witness"], {"x": 0, "y": 1})
        self.assertEqual(probe_value(model, "x", 0, upper={"y": 0})["outcome"], "infeasible")

    def test_rejects_invalid_names_and_projections(self):
        model = cp_model.CpModel()
        model.new_bool_var("x")
        model.new_bool_var("y")
        model.new_bool_var("y")
        for variable, value, kwargs in (
            ("missing", 1, {}),
            ("x", True, {}),
            ("x", 1, {"deterministic_budget": float("inf")}),
            ("x", 1, {"project": "missing"}),
            ("x", 1, {"project": "y"}),
            ("x", 1, {"project": []}),
            ("x", 1, {"fix": {"x": 0}}),
            ("x", 1, {"upper": {"missing": 0}}),
            ("y", 1, {}),
        ):
            with self.subTest(variable=variable, value=value, kwargs=kwargs), self.assertRaises(ValueError):
                probe_value(model, variable, value, **kwargs)


if __name__ == "__main__":
    unittest.main()
