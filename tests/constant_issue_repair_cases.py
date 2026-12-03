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
    machines = (
        problem.Machine([0] * 64, result["instrs"], problem.DebugInfo({}), n_cores=1),
        frozen_problem.Machine([0] * 64, result["instrs"], frozen_problem.DebugInfo({}), n_cores=1),
    )
    for machine in machines:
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


def test_shift_provenance_for_an_overlapping_vector_operand():
    source = kernel(
        [
            {"load": [["const", 16, 7]]},
            {"valu": [["vbroadcast", 24, 16]]},
            {"alu": [["+", 40, 16, 16]], "valu": [["vbroadcast", 64 + 8 * k, 16] for k in range(6)]},
            {"valu": [["+", 25, 24, 24]]},
            {"store": [["vstore", 16, 25]]},
        ]
    )
    result, report = recover(source, [0, 1, *([2] * 8), 3])
    (shift,) = report["moves"]
    assert shift["operation"] == 9
    assert shift["source_tick"] == 3
    assert shift["source_slot"] == ["+", 25, 24, 24]
    assert shift["output_slots"] == [{"engine": "alu", "slot_index": k} for k in range(1, 9)]
    assert result["instrs"][2]["alu"][1:] == [["+", 25 + k, 24 + k, 24 + k] for k in range(8)]
