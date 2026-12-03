"""Fail-closed checks at the native CFG postpass boundary."""

import pytest
from solver.control_dispatch.native_visit import exclusive_packet_uses, select_and_lower


def test_leaked_packet_word_cannot_be_observed_by_a_store():
    region = {"vload": 0, "packet": 10, "addr": 0, "root": 5, "child": 6, "root_ports": [], "child_ports": []}
    tape = [{"load": [["vload", 10, 0]]}, {"alu": [["+", 22, 17, 1]]}, {"store": [["store", 0, 22]]}]
    assert not exclusive_packet_uses(tape, region)
    tape.insert(2, {"load": [["const", 22, 9]]})
    assert exclusive_packet_uses(tape, region)


def test_retimed_slot_identity_mismatch_rejects_before_lowering():
    ssa = {
        "run_options": {"forest_height": 10, "batch_size": 256, "rounds": 16},
        "ops": [{"id": 1, "cycle": 0, "engine": "load", "slot": ["const", 9, 7]}],
    }
    with pytest.raises(ValueError, match="does not match"):
        select_and_lower(ssa, [{"load": [["const", 9, 8]]}])


def test_unsupported_shape_returns_the_original():
    original = [{"flow": [["halt"]]}]
    result, receipt = select_and_lower({"run_options": {}}, original)
    assert result is original and not receipt["selected"]
