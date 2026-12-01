"""Optional exact-fixture whole-image replay of the native dispatch probe."""

import os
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
    fixture = os.environ.get("NATIVE_DISPATCH_FIXTURE_DIR")
    if not fixture:
        pytest.skip("set NATIVE_DISPATCH_FIXTURE_DIR to the exact archived 895 fixture")
    from scripts.research.native_dispatch_fusion_check import verify

    result = verify(fixture)
    assert result == {"status": "OPTIMAL", "cycles": 10.0}
    assert verify(fixture, search_four=True) == {"status": "INFEASIBLE", "cycles": None}
    assert verify(fixture, search_four=True, replicated_relaxation=True) == {
        "status": "INFEASIBLE",
        "cycles": None,
    }
    assert verify(fixture, search_four=True, replicated_relaxation=True, free_fragment=True) == {
        "status": "INFEASIBLE",
        "cycles": None,
    }


def test_multiply_target_matches_three_doublings():
    import z3

    lane = z3.BitVec("dispatch_lane", 32)
    doubled = lane + lane
    doubled = doubled + doubled
    doubled = doubled + doubled
    solver = z3.SolverFor("QF_BV")
    solver.add(doubled != lane * 8)
    assert solver.check() == z3.unsat
