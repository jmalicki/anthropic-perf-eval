"""Optional exact-fixture whole-image replay of the native dispatch probe."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_fixed_image_splice_dual_layout():
    fixture = os.environ.get("NATIVE_DISPATCH_FIXTURE_DIR")
    if not fixture:
        pytest.skip("set NATIVE_DISPATCH_FIXTURE_DIR to the exact archived 895 fixture")
    from scripts.research.native_dispatch_splice import splice
    from scripts.study_bank_pointer import simulator_check

    image, metadata = splice(fixture)
    assert metadata["cut"] == 831 and metadata["capture"] == 787
    assert metadata["extra_dynamic_cycles"] == 7
    assert simulator_check(image)["cycles"] == 902


def test_boolean_key_needs_no_mask():
    import z3

    high, middle, low = z3.BitVecs("key_high key_middle key_low", 32)
    key = 4 * high + 2 * middle + low
    solver = z3.SolverFor("QF_BV")
    solver.add(*(z3.Or(bit == 0, bit == 1) for bit in (high, middle, low)))
    solver.add((key & 7) != key)
    assert solver.check() == z3.unsat


def test_fused_prefix_scratch_schedule_when_fixture_available():
    """Runs tests/native_dispatch_splice_cases.py in a child pytest (it loads pip OR-Tools)."""
    if not os.environ.get("NATIVE_DISPATCH_FIXTURE_DIR"):
        pytest.skip("set NATIVE_DISPATCH_FIXTURE_DIR to the exact archived 895 fixture")
    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(root / "tests" / "native_dispatch_splice_cases.py"),
            "-q",
            "-rA",
            "-p",
            "no:cacheprovider",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    print(r.stdout[-20000:])
    assert r.returncode == 0, r.stdout[-5000:] + r.stderr[-5000:]


def test_multiply_target_matches_three_doublings():
    import z3

    lane = z3.BitVec("dispatch_lane", 32)
    doubled = lane + lane
    doubled = doubled + doubled
    doubled = doubled + doubled
    solver = z3.SolverFor("QF_BV")
    solver.add(doubled != lane * 8)
    assert solver.check() == z3.unsat
