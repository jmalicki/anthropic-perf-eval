"""Runs tests/acceptance_cases.py in a child pytest (see its docstring): the acceptance harness's
oracle and Stage 1/2 checks use the pip OR-Tools package, which cannot share a process with
scheduler_rs. Shallow cases in the shallow tier, the deep ones (iso4 full oracle) in the deep tier."""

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
            str(HERE / "acceptance_cases.py"),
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


def test_acceptance_cases():
    _run("not deep and not ci_only")


@pytest.mark.deep
@pytest.mark.timeout(1800)  # the repo default (120 s) is shorter than the deep tier's child run
def test_acceptance_cases_deep():
    _run("deep")
