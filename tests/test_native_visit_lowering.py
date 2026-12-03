"""Fail-closed checks at the native CFG postpass boundary."""

import pytest
from solver.control_dispatch.native_visit import (
    exclusive_packet_uses,
    packet_versions_reach,
    scratch_writers,
    select_and_lower,
)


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


@pytest.mark.parametrize(("clobber", "cycle"), [(12, 3), (10, 4), (11, 4), (21, 7)])
def test_opaque_write_to_any_replaced_port_rejects(clobber, cycle):
    region = dict(vload=1, packet=10, root=4, select=6, selected=21, child=8)
    tape = [{} for _ in range(9)]
    tape[1] = {"load": [["vload", 10, 3]]}
    tape[6] = {"flow": [["vselect", 21, 53, 10, 11]]}
    assert packet_versions_reach(scratch_writers(tape), region)
    tape[cycle].setdefault("load", []).append(["const", clobber, 12345])
    assert not packet_versions_reach(scratch_writers(tape), region)


def test_packet_reader_can_share_its_bundle_with_next_write():
    region = dict(vload=1, packet=10, root=4, select=6, selected=21, child=8)
    writes = {12: [1, 4], 10: [1, 6], 11: [1, 6], 21: [6, 8]}
    assert packet_versions_reach(writes, region)
