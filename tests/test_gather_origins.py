"""Run the planner's native-solver regression in an isolated Python process."""

import os
import subprocess
import sys
from pathlib import Path


def test_narrow_ssa():
    cases = Path(__file__).with_name("gather_origins_cases.py")
    root = str(cases.resolve().parents[1])
    subprocess.run([sys.executable, str(cases)], check=True, env={**os.environ, "PYTHONPATH": root})
