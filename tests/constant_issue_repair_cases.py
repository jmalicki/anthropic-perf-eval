"""Regression checks for physical-clock preservation and paired-header literal selection."""

import pytest

import problem
from upstream.tests import frozen_problem

from scripts.research.constant_issue_repair import checked_ops, recover


def kernel(code):
    return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}


def test_joint_literal_engine_change_preserves_inputs_and_gaps():
    source = kernel(
        [
            {"load": [["const", 1, 7], ["const", 2, 3]]},
            {"load": [["const", 3, 1009], ["const", 4, 2039]], "flow": [["add_imm", 6, 1, 7]]},
            {"load": [["const", 5, 4013]]},
            {"alu": [["+", 7, 5, 6]]},
        ]
    )
    result, report = recover(source, [0, 0, 1, 1, 1, 1, 3])
    assert report["scheduled_ticks"] == 4
    assert report["cycles"] == 3
    for simulator in (problem, frozen_problem):
        machine = simulator.Machine([0] * 64, result["instrs"], simulator.DebugInfo({}), n_cores=1)
        machine.run()
        assert machine.cycle == report["cycles"]
    assert result["instrs"][2] == {}
    assert sorted((m["from"], m["to"]) for m in report["moves"]) == [("flow", "alu"), ("load", "flow")]
    assert result["instrs"][1]["alu"] == [["+", 6, 1, 1]]


def test_layout_specific_immediate_base_stays_dynamic():
    source = kernel(
        [
            {"load": [["vload", 8, 0]]},
            {"flow": [["add_imm", 32, 12, 17]], "load": [["const", 33, 193], ["const", 34, 521]]},
            {"load": [["const", 35, 65539]]},
        ]
    )
    # Header word four is the forest pointer. Its constant differs across layouts.
    with pytest.raises(ValueError, match="no recovered encoding"):
        recover(source, [0, 1, 1, 1, 1])


def test_seed_cannot_move_a_reader_before_its_producer():
    source = kernel([{"load": [["const", 7, 24]]}, {"alu": [["+", 8, 7, 7]]}])
    with pytest.raises(ValueError, match="source dependencies"):
        recover(source, [0, 0])
    with pytest.raises(ValueError, match="nonnegative integer"):
        recover(source, [True, 1])


def test_excludes_control_flow_and_wrong_source_issue_width():
    with pytest.raises(ValueError, match="straight-line"):
        checked_ops(kernel([{"flow": [["halt"]]}]))
    with pytest.raises(ValueError, match="issue width"):
        checked_ops(kernel([{"load": [["const", i, i] for i in range(3)]}]))
