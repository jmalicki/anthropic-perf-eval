"""Runs tests/count_bounds_cases.py in a child pytest.

solver.count_bounds uses the pip OR-Tools package, which cannot share a process with scheduler_rs
(importing both segfaults; see tests/test_kernel_lift.py), and the main suite imports scheduler_rs.
The shallow cases run in the shallow tier, the deep ones (CP-SAT enumerations of iso4) in the deep
tier. The child's output (MEASURED model sizes) is printed.
"""

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _run(marker):
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(HERE / "count_bounds_cases.py"),
            "-q",
            "-rA",
            "-s",
            "-p",
            "no:cacheprovider",
            "-m",
            marker,
        ],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    print(r.stdout[-20000:])
    assert r.returncode == 0, r.stdout[-5000:] + r.stderr[-5000:]


def test_count_bounds_cases():
    _run("not deep and not ci_only")


@pytest.mark.deep
def test_count_bounds_cases_deep():
    _run("deep")
