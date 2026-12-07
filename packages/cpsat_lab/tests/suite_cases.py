"""Standalone suite checks, runnable from the package root with unittest."""

import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cpsat_lab.suites import Probe, run_suite
from examples.service_capacity import build


class SuiteCases(unittest.TestCase):
    def setUp(self):
        self.baseline = build(expose_capacity=False)
        self.candidate = build(expose_capacity=True)

    def test_named_probes_keep_raw_reports_and_stage_specific_aggregates(self):
        probes = [
            Probe("unrestricted", ["served", r"accepted_\d+"]),
            Probe("job-zero-accepted", "served", fix={"accepted_0": 1}),
            Probe("cap-at-two", "served", upper={"served": 2}, stage="root"),
        ]
        result = run_suite(self.baseline, self.candidate, name="capacity", probes=probes, retain_domains=True)
        repeated = run_suite(self.baseline, self.candidate, name="capacity", probes=probes, retain_domains=True)
        self.assertEqual(result, repeated)
        self.assertEqual([row["name"] for row in result.report["probes"]], [probe.name for probe in probes])
        self.assertEqual(result.report["probes"][1]["report"]["fixes"], {"accepted_0": 1})
        self.assertEqual(result.report["probes"][2]["report"]["upper"], {"served": 2})
        self.assertEqual(result.domains["unrestricted"]["candidate"]["reported_domains"]["served"]["served"], [0, 2])
        for arm in ("baseline", "candidate"):
            self.assertEqual(len({row["report"][arm]["sha256"] for row in result.report["probes"]}), 1)
        summary = result.report["summary"]
        self.assertEqual(summary["probe_outcomes"], {"comparable": 3})
        self.assertEqual(summary["domain_relations"], {"candidate_tighter": 2, "equal": 1})
        self.assertEqual(summary["domain_conclusion"], "candidate_tighter")
        self.assertEqual(
            summary["projections_by_stage"]["presolve"]["served"],
            {"comparable_probes": 2, "relations": {"tighter": 2}, "removed_values": 4, "added_values": 0},
        )
        self.assertEqual(summary["projections_by_stage"]["root"]["served"]["comparable_probes"], 1)

    def test_excluded_pairs_do_not_contribute_to_domain_aggregates(self):
        probes = [
            Probe("comparison", "served"),
            Probe("one-arm-proof", "served", fix={"served": 3}),
            Probe("both-arms-proved", "served", fix={"served": 5}),
            Probe("tiny-budget", "served", deterministic_budget=1e-12),
        ]
        result = run_suite(self.baseline, self.candidate, name="capacity", probes=probes)
        _, one_arm, both_arms, tiny_budget = result.report["probes"]
        self.assertEqual(one_arm["outcome"], "inconclusive")
        self.assertEqual(one_arm["reason"], "one_arm_proved_infeasible")
        self.assertEqual(one_arm["report"]["baseline"]["status"], "UNKNOWN")
        self.assertEqual(one_arm["report"]["candidate"]["status"], "INFEASIBLE")
        self.assertEqual(both_arms["outcome"], "both_infeasible")
        self.assertEqual(tiny_budget["outcome"], "inconclusive")
        self.assertEqual(tiny_budget["reason"], "deterministic_budget_reached")
        self.assertEqual(tiny_budget["report"]["deterministic_budget_per_arm"], 1e-12)
        self.assertIn("between_arms", tiny_budget["report"])
        summary = result.report["summary"]
        self.assertEqual(summary["probe_outcomes"], {"comparable": 1, "inconclusive": 2, "both_infeasible": 1})
        self.assertEqual(summary["domain_relations"], {"candidate_tighter": 1})
        self.assertEqual(summary["domain_conclusion"], "inconclusive")
        self.assertEqual(summary["projections_by_stage"]["presolve"]["served"]["removed_values"], 2)
        self.assertIsNone(result.domains)

    def test_rejects_empty_or_duplicate_probe_identifiers(self):
        for names in ([], [" "], ["same", "same"]):
            probes = [Probe(name, "served") for name in names]
            with self.subTest(names=names), self.assertRaises(ValueError):
                run_suite(self.baseline, self.candidate, name="capacity", probes=probes)

    def test_cli_example_and_details(self):
        manifest = Path(__file__).resolve().parents[1] / "examples" / "service_capacity_suite.json"
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            baseline, candidate = directory / "baseline.pb", directory / "candidate.pb"
            self.assertTrue(self.baseline.export_to_file(str(baseline)))
            self.assertTrue(self.candidate.export_to_file(str(candidate)))
            details = directory / "details.json.gz"
            completed = subprocess.run(
                [sys.executable, "-m", "cpsat_lab.suite_cli", baseline, candidate, manifest, "--details", details],
                check=True,
                capture_output=True,
                text=True,
            )
            report = json.loads(completed.stdout)
            self.assertEqual(report["name"], "service-capacity")
            self.assertEqual(report["summary"]["probe_outcomes"], {"comparable": 2, "inconclusive": 1})
            with gzip.open(details, "rt", encoding="utf-8") as stream:
                saved = json.load(stream)
            self.assertEqual(saved["report"], report)
            self.assertEqual(list(saved["domains"]), [row["name"] for row in report["probes"]])
