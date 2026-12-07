from copy import deepcopy

import pytest

from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions


def test_recolor_keeps_full_vector_and_precommit_store_versions():
    logical = [
        {"load": [["const", 1, 16], ["const", 2, 0]]},
        {"load": [["vload", 16, 2]], "alu": [["+", 3, 1, 1]]},
        {"alu": [["+", 16, 16, 3]], "store": [["vstore", 1, 16]]},
        {"load": [["load", 0, 1]]},
    ]
    layout = ScratchLayout(logical, 24)
    tape = layout.lower(allocate(layout, 12))
    assert verify_versions(logical, tape, 24, 12) == 15
    assert tape[2]["store"][0][2] == tape[1]["load"][0][1]
    mutation = deepcopy(tape)
    mutation[2]["alu"][0][3] = mutation[0]["load"][0][1]
    with pytest.raises(ValueError, match="reaching word definition"):
        verify_versions(logical, mutation, 24, 12)


def test_recoloring_rejects_unmodeled_indirect_control_read():
    tape = [{"load": [["const", 3, 2]]}, {"flow": [["jump_indirect", 3]]}]
    with pytest.raises(ValueError, match="unsupported flow"):
        ScratchLayout(tape, 8)
    with pytest.raises(ValueError, match="unsupported flow"):
        verify_versions(tape, tape, 8, 8)


def test_reuse_gap_keeps_independent_values_apart_and_preserves_incumbent():
    tape = [
        {"load": [["const", 0, 1]]},
        {"store": [["store", 0, 0]], "load": [["const", 0, 2]]},
        {"store": [["store", 0, 0]]},
    ]
    layout = ScratchLayout(tape, 2)
    assert layout.lower(allocate(layout, 2)) == tape
    recolored = layout.lower(allocate(layout, 2, reuse_gap=1))
    assert recolored[0]["load"][0][1] != recolored[1]["load"][0][1]
    assert verify_versions(tape, recolored, 2, 2) == 4
    with pytest.raises(ValueError, match="no physical scratch placement"):
        allocate(layout, 1, reuse_gap=1)
    with pytest.raises(ValueError, match="nonnegative"):
        allocate(layout, 2, reuse_gap=-1)
    assert layout.lower(allocate(layout, 2)) == tape


def test_repack_one_resolves_a_guarded_first_fit_failure():
    tape = [
        {},
        {"load": [["const", 2, 7]]},
        {},
        {"load": [["const", 1, 6]]},
        {},
        {"load": [["const", 3, 8]], "store": [["store", 1, 1]]},
        {"load": [["const", 0, 5]], "store": [["store", 2, 2], ["store", 3, 3]]},
        {},
        {"store": [["store", 0, 0]]},
    ]
    layout = ScratchLayout(tape, 4)
    with pytest.raises(ValueError, match="no physical scratch placement"):
        allocate(layout, 3, reuse_gap=1)
    assignment = allocate(layout, 3, reuse_gap=1, repack_one=True)
    output = layout.lower(assignment)
    assert verify_versions(tape, output, 4, 3) == 8
    # The same physical word is reused only by the bindings with an idle cycle.
    assert output[3]["load"][0][1] == output[6]["load"][0][1]
    with pytest.raises(ValueError, match="no physical scratch placement"):
        allocate(layout, 2, reuse_gap=1, repack_one=True)


def test_reported_tail_excludes_own_issue_cycle():
    from scripts.research.retiming_scratch import window_work

    tape = [
        {"load": [["const", 0, 2]]},
        {"flow": [["add_imm", 1, 0, 1]]},
        {"store": [["store", 0, 1]]},
    ]
    rows = window_work(tape, [(1, 1), (0, 2), (0, 3)])
    assert [row["issues"] for row in rows] == [{"flow": 1}, {"load": 1}, {}]
