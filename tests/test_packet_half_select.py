"""Runs tests/packet_half_select_cases.py in a child pytest.

The case builds CP-SAT models through solver.count_bounds (packet_readout.py imports the pip
OR-Tools package at module level; packet_half_select.py imports it inside functions), and the pip
OR-Tools package segfaults next to scheduler_rs in one process (tests/test_no_toplevel_ortools.py);
the main suite imports scheduler_rs.
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_packet_half_select_cases():
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(HERE / "packet_half_select_cases.py"),
            "-q",
            "-rA",
            "-p",
            "no:cacheprovider",
            "-m",
            "not deep and not ci_only",
        ],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    print(r.stdout[-20000:])
    assert r.returncode == 0, r.stdout[-5000:] + r.stderr[-5000:]
