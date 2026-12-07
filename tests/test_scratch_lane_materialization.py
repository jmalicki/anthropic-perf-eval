"""Run the scratch-lane materialization cases outside the native scheduler process."""

import subprocess
import sys
from pathlib import Path


def test_scratch_lane_materialization_cases():
    cases = Path(__file__).with_name("scratch_lane_materialization_cases.py").resolve()
    root = cases.parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
