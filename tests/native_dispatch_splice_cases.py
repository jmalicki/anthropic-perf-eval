"""Child-process case of tests/test_native_dispatch_splice.py.

scripts/research/native_dispatch_fusion_check.py imports the pip OR-Tools package, which segfaults
next to scheduler_rs in one process (tests/test_no_toplevel_ortools.py), so this case runs in a
child pytest started by tests/test_native_dispatch_splice.py.
"""

import os

import pytest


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
