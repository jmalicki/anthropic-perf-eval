import pytest

import problem
from scripts.research.calendar_unit_fma import rewrite
from verification.packet_layout_frame import compare


def test_unit_products_lower_in_place_and_dead_setup_preserves_counted_bundles():
    tape = [
        {"load": [["const", 0, -1], ["const", 40, 1]]},
        {"valu": [["vbroadcast", 0, 0]]},
        {"valu": [["==", 24, 16, 16]]},
        {"valu": [["multiply_add", 32, 8, 0, 16], ["multiply_add", 48, 24, 8, 16]]},
        {"store": [["store", 40, 32], ["store", 40, 48]]},
    ]
    result, report = rewrite(tape)
    assert report == {
        "lowered_live_fmas": 2,
        "removed_pure_slots": {"load:const": 1, "valu:vbroadcast": 1, "valu:==": 1},
    }
    assert result[1] == result[2] == {"valu": []}
    assert result[3] == {"valu": [["-", 32, 16, 8], ["+", 48, 16, 8]]}
    assert compare(tape, result) == "PROVED"
    for code in (tape, result):
        machine = problem.Machine([0, 0], code, problem.DebugInfo({}))
        machine.run()
        assert machine.cycle == 5


def test_unit_proof_uses_precommit_words_and_keeps_shared_constant_setup():
    tape = [
        {"load": [["const", 0, 4294967295]]},
        {"valu": [["vbroadcast", 0, 0]]},
        {"load": [["const", 3, 2]], "valu": [["multiply_add", 32, 0, 8, 16]]},
        {"valu": [["multiply_add", 48, 0, 8, 16]], "store": [["vstore", 40, 32]]},
        {"store": [["vstore", 40, 48]]},
    ]
    result, report = rewrite(tape)
    assert report == {"lowered_live_fmas": 1, "removed_pure_slots": {}}
    assert result[2]["valu"] == [["-", 32, 16, 8]]
    assert result[3] == tape[3]
    assert compare(tape, result) == "PROVED"
    assert rewrite(tape, lower_fmas=False)[0] == tape


def test_whole_kernel_peephole_refuses_control_flow():
    with pytest.raises(ValueError, match="straight-line"):
        rewrite([{"flow": [["jump", 0]]}])
