"""Runs tests/frozen_packet_batch_cases.py in a child pytest.

The cases import scripts/research modules whose import closure loads the pip OR-Tools package
(scripts/research/demanded_packet_select.py -> reduced_exact.py), which segfaults next to
scheduler_rs in one process (tests/test_no_toplevel_ortools.py); the main suite imports
scheduler_rs. The shallow case runs in the shallow tier, the two deep ones in the deep tier.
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
            str(HERE / "frozen_packet_batch_cases.py"),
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


def test_frozen_packet_batch_cases():
    _run("not deep and not ci_only")


@pytest.mark.deep
def test_frozen_packet_batch_cases_deep():
    _run("deep")
