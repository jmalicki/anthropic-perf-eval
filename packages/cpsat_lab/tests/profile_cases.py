"""Standalone checks, runnable from the package root with unittest."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import compare_domains, compare_models
from examples.service_capacity import build


def wire(model):
    proto = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    return proto.SerializeToString(deterministic=True)


def feasible_projections(model):
    model = model.clone()
    model.clear_objective()
    accepted = [
        model.get_bool_var_from_proto_index(i)
        for i, v in enumerate(model.proto.variables)
        if v.name.startswith("accepted_")
    ]
    served = model.get_int_var_from_proto_index(
        next(i for i, v in enumerate(model.proto.variables) if v.name == "served")
    )

    class Capture(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.values = set()

        def on_solution_callback(self):
            self.values.add((self.value(served), *(self.value(v) for v in accepted)))

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    solver.parameters.enumerate_all_solutions = True
    capture = Capture()
    assert solver.status_name(solver.solve(model, capture)) == "OPTIMAL"
    return capture.values


class ProfileCases(unittest.TestCase):
    def test_interval_comparison_preserves_holes(self):
        result = compare_domains({"x": [0, 1, 4, 6], "y": [1, 2]}, {"x": [0, 0, 3, 5], "y": [2, 2]})
        self.assertEqual(result["relations"], {"mixed": 1, "tighter": 1})
        self.assertEqual((result["removed_values"], result["added_values"]), (3, 1))
        for invalid in ([], [2], [3, 2], [0, 2, 2, 3]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare_domains({"x": invalid}, {"x": [0, 1]})

    def test_infeasible_probe_retains_conditions_and_status(self):
        model = build(expose_capacity=True)
        result = compare_models(model, model, project="served", fix={"served": 3})
        self.assertEqual(result.report["projections"], ["served"])
        self.assertEqual(result.report["baseline"]["status"], "INFEASIBLE")
        self.assertNotIn("between_arms", result.report)

    def test_service_capacity_pruning_preserves_feasible_projections(self):
        baseline, candidate = build(expose_capacity=False), build(expose_capacity=True)
        projections = feasible_projections(baseline)
        self.assertEqual(projections, feasible_projections(candidate))
        self.assertEqual({row[0] for row in projections}, {0, 1, 2})
        result = compare_models(baseline, candidate, project=["served", r"accepted_\d+"], retain_domains=True)
        self.assertEqual(result.domains["baseline"]["reported_domains"]["served"]["served"], [0, 4])
        self.assertEqual(result.domains["candidate"]["reported_domains"]["served"]["served"], [0, 2])
        self.assertEqual(result.report["between_arms"]["served"]["relations"], {"tighter": 1})

    def test_live_models_keep_objectives_hints_and_probes(self):
        model = cp_model.CpModel()
        x, y = model.new_int_var(0, 4, "x"), model.new_int_var(0, 4, "y")
        model.add(x == y)
        model.maximize(x)
        model.add_hint(x, 4)
        model.add_hint(y, 4)
        other = model.clone()
        snapshots = (wire(model), wire(other))
        for stage in ("presolve", "root"):
            result = compare_models(
                model, other, project="x", fix={"y": 3}, upper={"x": 3}, stage=stage, retain_domains=True
            )
            self.assertEqual(result.domains["candidate"]["reported_domains"]["x"]["x"], [3, 3])
            self.assertEqual((wire(model), wire(other)), snapshots)
        self.assertIn("objective", str(model.proto))
        self.assertIn("solution_hint", str(model.proto))

    def test_wire_bytes_and_path_parity_and_details(self):
        data = wire(build(expose_capacity=True))
        proto = cp_model_pb2.CpModelProto.FromString(data)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pb"
            path.write_bytes(data)
            result = compare_models(proto, path, project="served", retain_domains=True)
            other = compare_models(data, data, project="served", retain_domains=True)
            self.assertEqual(result.report["baseline"]["sha256"], result.report["candidate"]["sha256"])
            self.assertEqual(result.domains, other.domains)
            self.assertEqual(result.report["between_arms"], other.report["between_arms"])
            for name in ("details.json", "details.json.gz"):
                details = Path(directory) / name
                result.write_details(details)
                opener = gzip.open if details.suffix == ".gz" else open
                with opener(details, "rt", encoding="utf-8") as stream:
                    self.assertEqual(json.load(stream), {"report": result.report, "domains": result.domains})
                with self.assertRaises(FileExistsError):
                    result.write_details(details)

    def test_invalid_inputs_and_missing_details(self):
        model = build(expose_capacity=True)
        for kwargs in (
            {"project": "missing"},
            {"project": []},
            {"project": ["served", "served"]},
            {"project": "served", "stage": "other"},
            {"project": "served", "deterministic_budget": 0},
            {"project": "served", "fix": {"missing": 1}},
            {"project": "served", "upper": {"served": True}},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                compare_models(model, model, **kwargs)
        with self.assertRaises(TypeError):
            compare_models(object(), model, project="served")
        result = compare_models(model, model, project="served")
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, "retain_domains"):
            result.write_details(Path(directory) / "details.json")


if __name__ == "__main__":
    unittest.main()
