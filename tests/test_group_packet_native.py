"""group_packet_native.build solves CP-SAT with Python OR-Tools, which must not load in the main
pytest process (it segfaults next to scheduler_rs), so the builds run in a child interpreter."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _build(profile: str, cases: int) -> dict:
    code = (
        "import json, sys; from scripts.research.group_packet_native import build; "
        "row = build(sys.argv[1], cases=int(sys.argv[2])); row.pop('bundles'); print(json.dumps(row))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, profile, str(cases)], cwd=ROOT, capture_output=True, text=True, timeout=300
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.deep
def test_spec_lowering_of_the_full_group_is_checked_and_optimal_for_its_family():
    full = _build("full", 16)
    assert full["status"] == "OPTIMAL" and full["cycles"] == full["lower"]
    assert full["cycles"] < full["literal_cycles"] and full["packets"] == 8
    half = _build("half", 8)
    assert half["cycles"] >= full["cycles"]
