"""Standalone checks for explicit semantic-name alignment."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab.alignment import compare_aligned_models
from cpsat_lab.profile import compare_models


def build(names, *, reverse=False):
    model = cp_model.CpModel()
    variables = {
        name: model.new_int_var(0, 4, names[name]) for name in (("source", "total") if reverse else ("total", "source"))
    }
    model.add(variables["total"] == variables["source"] + 1)
    model.maximize(variables["total"])
    model.add_hint(variables["source"], 3)
    return model


def wire_proto(model):
    return text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())


class AlignmentCases(unittest.TestCase):
    def test_reordered_exports_use_semantic_names_and_preserve_sources(self):
        baseline_names = {"total": "legacy_total", "source": "legacy_source"}
        candidate_names = {"total": "result", "source": "input"}
        baseline = build(baseline_names)
        initial_baseline = wire_proto(baseline).SerializeToString(deterministic=True)
        initial_candidate = wire_proto(build(candidate_names, reverse=True)).SerializeToString(deterministic=True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "candidate.pb"
            raw_candidate = b"\x0a\x00" + initial_candidate  # Explicit empty name is absent from canonical bytes.
            path.write_bytes(raw_candidate)
            result = compare_aligned_models(
                baseline,
                path,
                baseline_names=baseline_names,
                candidate_names=candidate_names,
                project="total",
                fix={"source": 2},
                upper={"total": 3},
                deterministic_budget=1,
                retain_domains=True,
            )
            self.assertEqual(path.read_bytes(), raw_candidate)

        self.assertEqual(wire_proto(baseline).SerializeToString(deterministic=True), initial_baseline)
        self.assertEqual(
            result.report["alignment"],
            {
                "baseline": {"source_sha256": hashlib.sha256(initial_baseline).hexdigest(), "names": baseline_names},
                "candidate": {"source_sha256": hashlib.sha256(raw_candidate).hexdigest(), "names": candidate_names},
            },
        )

        identity = {"total": "total", "source": "source"}
        expected = compare_models(
            build(identity),
            build(identity, reverse=True),
            project="total",
            fix={"source": 2},
            upper={"total": 3},
            deterministic_budget=1,
            retain_domains=True,
        )
        for arm in ("baseline", "candidate"):
            self.assertEqual(result.report[arm], expected.report[arm])
            self.assertEqual(result.domains[arm]["reported_domains"]["total"], {"total": [3, 3]})
        self.assertEqual(result.report["between_arms"], expected.report["between_arms"])
        self.assertEqual(result.domains, expected.domains)

    def test_mapped_names_can_swap(self):
        baseline_names = {"total": "total", "source": "source"}
        candidate_names = {"total": "source", "source": "total"}
        baseline = wire_proto(build(baseline_names))
        candidate = wire_proto(build(candidate_names))
        initial_candidate = candidate.SerializeToString(deterministic=True)
        result = compare_aligned_models(
            baseline,
            candidate,
            baseline_names=baseline_names,
            candidate_names=candidate_names,
            project=["total", "source"],
            fix={"source": 2},
            deterministic_budget=1,
            retain_domains=True,
        )
        self.assertEqual(candidate.SerializeToString(deterministic=True), initial_candidate)
        self.assertEqual(result.report["baseline"]["sha256"], result.report["candidate"]["sha256"])
        self.assertEqual(result.domains["candidate"]["reported_domains"]["source"], {"source": [2, 2]})

    def test_invalid_maps_fail_closed(self):
        model = cp_model.CpModel()
        for name in ("a", "b", "duplicate", "duplicate", "x", "auxiliary"):
            model.new_int_var(0, 4, name)
        good = {"left": "a", "right": "b"}
        invalid = (
            ({}, {}, "left", {}, "same nonempty set"),
            (good, {"left": "a"}, "left", {}, "same nonempty set"),
            ({"left": "", "right": "b"}, good, "left", {}, "nonempty strings"),
            (good, {"left": "a", "right": "a"}, "left", {}, "at most once"),
            (good, {"left": "missing", "right": "b"}, "left", {}, "names are missing"),
            (good, {"left": "duplicate", "right": "b"}, "left", {}, "is ambiguous"),
            ({"x": "a"}, {"x": "b"}, "x", {}, "collides with an unmapped variable"),
            (good, good, "left|auxiliary", {}, "projection selects an unmapped variable"),
            (good, good, "left", {"auxiliary": 1}, "probe variable has no semantic mapping"),
        )
        data = wire_proto(model).SerializeToString(deterministic=True)
        for baseline_names, candidate_names, project, fix, error in invalid:
            with (
                self.subTest(baseline_names=baseline_names, candidate_names=candidate_names, project=project),
                self.assertRaisesRegex(ValueError, error),
            ):
                compare_aligned_models(
                    data,
                    data,
                    baseline_names=baseline_names,
                    candidate_names=candidate_names,
                    project=project,
                    fix=fix,
                    deterministic_budget=1,
                )


if __name__ == "__main__":
    unittest.main()
