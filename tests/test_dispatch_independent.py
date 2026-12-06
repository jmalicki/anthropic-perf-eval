"""Replay the independent classifier in a child process without importing OR-Tools here."""

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/research/dispatch_independent.py"
RECEIPT = ROOT / "docs/research/dispatch-choice-schedule/independent.json"


def run_receipt(path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--verify", str(path)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def test_all_cases_and_both_physical_machines():
    result = run_receipt(RECEIPT)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"physical_executions": 1536, "runs": 6}


def test_corrupted_proof_and_calendar_are_rejected(tmp_path):
    source = json.loads(RECEIPT.read_text())
    source["runs"][0]["solver"]["bound"] = 0
    corrupted = tmp_path / "bad.json"
    corrupted.write_text(json.dumps(source))
    result = run_receipt(corrupted)
    assert result.returncode != 0
    assert "unproved optimality" in result.stderr
    source = json.loads(RECEIPT.read_text())
    source["runs"][0]["calendar"]["common"].pop()
    corrupted.write_text(json.dumps(source))
    result = run_receipt(corrupted)
    assert result.returncode != 0
    assert "calendar is missing a source issue" in result.stderr
