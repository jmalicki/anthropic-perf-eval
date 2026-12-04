"""Check constant setup synthesis through physical def-use and paired-header replay."""

import pytest

from scripts.research.constant_splat_calendar import (
    Versions,
    apply,
    best_literal_port_setup,
    compact_earlier_broadcasts,
    literal_port_proposals,
    paired_constants,
    proposals,
)


def test_literal_ports_reclaim_dead_setup_and_only_write_observed_lanes():
    tape = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 6, 28]]},
            {"flow": [["add_imm", 9, 6, 15]]},
            {"valu": [["vbroadcast", 40, 9]]},
            {"store": [["store", 6, 40]]},
        ],
    }
    output, report = best_literal_port_setup(tape)
    assert report["issue_changes"] == {"valu": -1}
    assert report["chosen"]["lanes_saved"] == 8
    assert report["chosen"]["inserted"] == ((1, "flow", ("add_imm", 40, 0, 43)),)
    assert output["instrs"][2] == {"valu": []}
    assert output["instrs"][3] == tape["instrs"][3]


def test_literal_ports_require_shape_for_proved_live_constants():
    tape = {"forest_height": 3, "batch_size": 8, "instrs": []}
    with pytest.raises(ValueError, match="rounds must be an integer"):
        best_literal_port_setup(tape)
    with pytest.raises(ValueError, match="n_nodes must match"):
        best_literal_port_setup(tape | {"rounds": 2, "n_nodes": 12})


def test_literal_flow_can_use_a_nonzero_live_constant():
    # At the reopened FLOW slot every word already has a nonzero definition.
    # Its same-bundle store still reads the previous version of scratch 40.
    initialized = [{"valu": [["==", base + i, 0, 0] for i in range(0, 48, 8)]} for base in range(0, 1536, 48)]
    tape = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            *initialized,
            {"load": [["const", 7, 31]]},
            {
                "flow": [["add_imm", 9, 7, 11]],
                "store": [["store", 7, 40]],
                "load": [["const", 53, 9], ["const", 54, 10]],
            },
            {"valu": [["vbroadcast", 40, 9]]},
            {"store": [["store", 7, 40]]},
        ],
    }
    constants = paired_constants(tape)
    plan = next(
        plan
        for plan in literal_port_proposals(tape, constants, Versions(tape["instrs"]))
        if plan.goal[2][0] == "vbroadcast"
    )
    ((cycle, engine, (_, dest, base, immediate)),) = plan.inserted
    assert (cycle, engine, dest) == (33, "flow", 40)
    assert constants[33][base] == 1
    assert immediate == 41
    rewritten = apply(tape, plan, preserve_charged_rows=True)
    assert rewritten["instrs"][33]["store"] == tape["instrs"][33]["store"]


def test_constant_chain_is_recreated_around_an_older_live_destination_read():
    tape = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 40, 10], ["const", 41, 16]], "valu": [["==", 64, 0, 0]]},
            {"valu": [["+", 72, 64, 64]], "alu": [["+", 43, 80, 0]]},
            {"valu": [["+", 88, 64, 72], ["-", 80, 104, 72]], "store": [["store", 40, 43]]},
            {"valu": [["multiply_add", 80, 80, 88, 104]]},
            {"store": [["vstore", 40, 80]]},
        ],
    }
    plans = {
        plan.mode: plan
        for plan in proposals(tape, paired_constants(tape), Versions(tape["instrs"]))
        if plan.goal[0] == 3
    }
    lanes = plans["scalar-lanes"]
    splat = plans["scalar-and-broadcast"]
    assert lanes.lanes_saved > splat.lanes_saved > 0
    assert all(cycle >= 1 for cycle, _, _ in lanes.inserted)
    replacement = apply(tape, lanes)
    assert replacement["instrs"][1]["alu"][0] == ["+", 43, 80, 0]
    apply(tape, splat)


def test_equal_cost_setup_coalesces_constant_lanes_without_crossing_older_readers():
    kernel = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 10, 16], ["const", 12, 11]]},
            {"load": [["const", 11, 6]]},
            {"store": [["store", 12, 32]]},
            {"alu": [["+", 32 + lane, 10, 0] for lane in range(8)], "valu": [["vbroadcast", 80, 11]]},
            {"store": [["vstore", 12, 32]]},
            {"store": [["vstore", 12, 80]]},
        ],
        "physical_postpass": {"result_instruction_sha256": "parent"},
    }
    prepared, changes = compact_earlier_broadcasts(kernel)
    assert [row["mode"] for row in changes] == ["coalesced-broadcast", "hoisted-broadcast"]
    assert [row["lanes_saved"] for row in changes] == [0, 0]
    # Both definitions can issue in tick 2. Its store still reads the old s32.
    assert prepared["instrs"][2]["valu"] == [["vbroadcast", 32, 10], ["vbroadcast", 80, 11]]
    assert prepared["instrs"][2]["store"] == kernel["instrs"][2]["store"]
    assert prepared["instrs"][3] == {}
    assert "physical_postpass" not in prepared
    assert kernel["physical_postpass"]["result_instruction_sha256"] == "parent"
    unchanged, extra = compact_earlier_broadcasts(prepared)
    assert unchanged == prepared and not extra


def test_uniform_setup_hoists_scalar_arithmetic_and_replaces_vector_arithmetic():
    # The -6 result is absent from scratch until the eight subtractions.
    # The vector shift produces 16, already available as a scalar at tick 1.
    kernel = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 10, 16], ["const", 11, 10]], "valu": [["==", 64, 0, 0]]},
            {"valu": [["+", 72, 64, 64]]},
            {"valu": [["+", 80, 64, 72]], "alu": [["-", 32 + i, 11, 10] for i in range(8)]},
            {"valu": [["<<", 88, 72, 80]]},
            {"store": [["vstore", 10, 88], ["vstore", 0, 32]]},
        ],
    }
    prepared, changes = compact_earlier_broadcasts(kernel, include_arithmetic=True)
    assert prepared["instrs"][1]["alu"] == kernel["instrs"][2]["alu"]
    assert ["vbroadcast", 88, 10] in prepared["instrs"][1]["valu"]
    assert all(row["lanes_saved"] == 0 for row in changes)
    assert compact_earlier_broadcasts(prepared, include_arithmetic=True) == (prepared, [])
