"""Runs tests/child_select_fragment_cases.py in a child pytest.

The cases use scripts/research/reduced_exact.py, which imports the pip OR-Tools package; that cannot
share a process with scheduler_rs (see tests/test_count_bounds.py). Shallow cases run here, the
CP-SAT case in the deep tier.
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
            str(HERE / "child_select_fragment_cases.py"),
            "-q",
            "-rA",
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


def test_child_select_fragment_cases():
    _run("not deep and not ci_only")


@pytest.mark.deep
def test_child_select_fragment_cases_deep():
    _run("deep")
