"""Check the source projection in a separate OR-Tools process."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/research/late_bit_time_index.py"


def test_original_native_incumbent_satisfies_both_relaxations():
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--verify-incumbent",
            "--horizon",
            "134",
            "--pair",
        ],
        check=True,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    interval, indexed = map(json.loads, result.stdout.splitlines())
    assert [interval["encoding"], indexed["encoding"]] == ["interval", "indexed"]
    for row in (interval, indexed):
        assert row["incumbent_check"]["objective"] == 134
        assert row["incumbent_check"]["engine_peaks"] == {
            "alu": 12,
            "flow": 1,
            "load": 2,
            "store": 2,
            "valu": 6,
        }
        assert row["distinct_active_clocks"] == 1412
    assert interval["time_booleans"] == 0
    assert indexed["time_booleans"] > 0


def test_invalid_budget_is_rejected_before_solve():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--budget", "nan"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode != 0
    assert "positive finite" in result.stderr
