"""Check that preparation consuming the entire comparison allowance prevents another solve."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ortools.sat.python import cp_model

from cpsat_lab import HintPreparation
from cpsat_lab._model import snapshot

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "issue_hint_study", ROOT / "docs/research/issue-hint-preparation/study.py"
)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class ExhaustedBudget(unittest.TestCase):
    def test_final_arm_skipped_at_or_past_total(self):
        model = cp_model.CpModel()
        model.minimize(model.new_int_var(1, 1, "makespan"))
        raw = snapshot(model)
        for consumed in (2.0, 2.001):
            with self.subTest(consumed=consumed), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "result"
                prepared = HintPreparation(raw, 1, "UNKNOWN", None, consumed)
                solver = cp_model.CpSolver()
                with (
                    patch.object(study, "prepare_issue_hint", return_value=prepared),
                    patch.object(cp_model, "CpSolver", side_effect=[solver]) as start,
                ):
                    study.compare(raw, 1, output)
                start.assert_called_once()
                report = json.loads((output / "report.json").read_text())
                self.assertEqual(report["preparation_dtime"], consumed)
                self.assertEqual(report["direct"]["status"], "OPTIMAL")
                self.assertEqual(
                    report["prepared"],
                    {"status": "BUDGET_EXHAUSTED", "makespan": None, "bound": None, "dtime": 0.0, "branches": 0},
                )
                self.assertFalse((output / "solution.json").exists())
