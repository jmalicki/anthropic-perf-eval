"""Runs tests/cpsat_model_sizes_cases.py (scripts/cpsat_model_sizes.py) in a child pytest.

The cases build and presolve models with the pip OR-Tools package, which cannot share a process
with scheduler_rs (importing both segfaults; see tests/test_count_bounds.py), and the main suite
imports scheduler_rs.
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_cpsat_model_sizes_cases():
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(HERE / "cpsat_model_sizes_cases.py"),
            "-q",
            "-rA",
            "-p",
            "no:cacheprovider",
        ],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=600,
    )
    print(r.stdout[-20000:])
    assert r.returncode == 0, r.stdout[-5000:] + r.stderr[-5000:]
