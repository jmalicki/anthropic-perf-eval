"""Runs packages/cpsat_lab/tests/case_floor_cases.py in a child pytest.

The cases import the pip OR-Tools Python solver and `cpsat_lab` (not installed in the project
venv), so they run in their own process with packages/cpsat_lab on PYTHONPATH, outside the
scheduler_rs pytest process. The CP-SAT solves are a few tiny models (seconds), so the test stays
in the shallow tier and every PR runs it.
"""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "packages/cpsat_lab/tests/case_floor_cases.py"


def test_cpsat_lab_case_floor_cases():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT / "packages/cpsat_lab"), str(ROOT)))
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(CASES)], cwd=ROOT, env=env, check=True
    )
