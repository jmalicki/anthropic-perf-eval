"""Tape-independent checks for guarded benchmark construction."""

import pytest

import problem
from scripts.research.frozen_frame_envelope import analyze
from scripts.research.public_880_dual import dispatch, emit, input_image, trace_machine
from upstream.tests import frozen_problem


@pytest.mark.parametrize(
    ("model", "header", "expected"),
    [
        (frozen_problem, 7, 17),
        (problem, 8, 18),
    ],
)
def test_guard_routes_to_exactly_one_arm(model, header, expected):
    seven = [{"load": [["const", 64, 17]]}]
    eight = [{"load": [["const", 64, 18]]}]
    tape, paths = dispatch(seven, eight)
    image = input_image(model, 123)
    machine = trace_machine(model)(image, tape)
    machine.run()
    assert machine.path == paths[header]
    assert machine.cores[0].scratch[64] == expected
    assert machine.mem == image


def test_prior_lane_load_records_footprint_and_observes_logical_predecessor():
    tape = [{"load": [["vload", 8, 4]]}, {}]
    snapshots = []
    access_log = []
    analyze(
        tape,
        list(range(12)),
        access_log,
        scratch_entry={4: 1},
        observe_scratch=lambda _, state: snapshots.append(tuple(state[8:16])),
        prior_lane_loads=frozenset({(0, 0)}),
    )
    assert access_log == [(0, "load", frozenset({1}), 8)]
    assert snapshots[1] == tuple(frozenset({word}) for word in range(8))


def test_emit_keeps_existing_different_artifact(tmp_path):
    original = [{"load": [["const", 64, 17]]}]
    changed = [{"load": [["const", 64, 18]]}]
    digest = emit(tmp_path, "test", original)
    assert emit(tmp_path, "test", original) == digest
    with pytest.raises(ValueError, match="exists with different bytes"):
        emit(tmp_path, "test", changed)
    assert emit(tmp_path, "test", original) == digest
