"""Check constant setup synthesis through physical def-use and paired-header replay."""

from scripts.research.constant_splat_calendar import Versions, apply, paired_constants, proposals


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
