from copy import deepcopy
import pytest
from verification.packet_layout_frame import compare


def test_select_xor_distribution_keeps_all_memory_including_aliases():
    original = [
        {"alu": [["^", 20, 1, 3], ["^", 21, 2, 3]]},
        {"flow": [["select", 22, 0, 20, 21]]},
        {"store": [["store", 4, 22]]},
        {"load": [["load", 23, 5]]},
        {"store": [["store", 6, 23]]},
    ]
    routed = [
        {"flow": [["select", 20, 0, 1, 2]]},
        {"alu": [["^", 22, 3, 20]]},
        *original[2:],
    ]
    assert compare(original, routed) == "PROVED"
    broken = deepcopy(routed)
    broken[0]["flow"][0][-1] = 7
    assert compare(original, broken) == "UNKNOWN"
    assert compare(original, [*routed[:2], routed[3], routed[2], routed[4]]) == "UNKNOWN"


def test_rejects_incompatible_machine_program():
    with pytest.raises(ValueError, match="capacity"):
        compare([], [{"load": [["const", i, i] for i in range(3)]}])
    with pytest.raises(ValueError, match="straight-line"):
        compare([], [{"flow": [["jump", 1]]}])


def test_memory_lane_addresses_do_not_wrap_like_alu_values():
    from verification.packet_layout_frame import PacketTerms

    terms = PacketTerms()
    end = terms.const(2**32 - 1)
    assert terms.word_address(end, 1) != terms.binop("+", end, terms.const(1))
    with pytest.raises(ValueError, match="trapping"):
        compare([], [{"alu": [["//", 4, 0, 1]]}])
