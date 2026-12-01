import multiprocessing

import pytest

from solver.count_bounds.record_geometry import Geometry, solve as solve_geometry, verify


def solve(geometry, **options):
    # The test suite may also import the native scheduler, which links a
    # different build of OR-Tools on some platforms.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        return pool.apply(solve_geometry, (geometry,), options)


def test_shared_deep_layout_requires_a_slot_choice():
    geometry = Geometry(width=8, path_bits=2, parent_words=3, descendant_words=3, row_limit=15)
    assert solve(geometry, fixed_lanes=True)["status"] == "INFEASIBLE"
    span = solve(geometry, fixed_lanes=False)
    assert span["status"] == "OPTIMAL"
    assert span["bound"] == span["witness"]["row_words"] == 15

    slots = solve(geometry, fixed_lanes=False, objective="distinct_lanes")
    assert slots["status"] == "OPTIMAL"
    assert slots["bound"] == slots["witness"]["distinct_lanes"] == 4
    roles = solve(geometry, fixed_lanes=False, objective="role_lanes")
    assert roles["status"] == "OPTIMAL"
    assert roles["bound"] == roles["witness"]["role_lanes"] == 4
    assert verify(geometry, roles["witness"], fixed_lanes=False) == 4
    with pytest.raises(ValueError, match="depend on the path"):
        verify(geometry, roles["witness"], fixed_lanes=True)


def test_smaller_payload_allows_a_fixed_lookup_with_space_cost():
    geometry = Geometry(width=8, path_bits=2, parent_words=1, descendant_words=2, row_limit=16)
    fixed = solve(geometry, fixed_lanes=True)
    varying = solve(geometry, fixed_lanes=False)
    assert fixed["status"] == varying["status"] == "OPTIMAL"
    assert fixed["bound"] == 11
    assert varying["bound"] == 9
    assert verify(geometry, fixed["witness"], fixed_lanes=True) == 2

    broken = fixed["witness"] | {"legacy_start": fixed["witness"]["row_words"] - 7}
    with pytest.raises(ValueError, match="escapes the row"):
        verify(geometry, broken, fixed_lanes=True)
