from copy import deepcopy

from scripts.research.physical_affine_windows import census, materialize
from verification.packet_layout_frame import compare


def kernel_with_split_join():
    tape = [
        {"load": [["const", 1, 10], ["const", 2, 2]]},
        {"load": [["vload", 80, 1], ["const", 3, 3]]},
        {"load": [["const", 4, 4], ["const", 5, 5]], "valu": [["vbroadcast", 8, 2], ["vbroadcast", 16, 3]]},
        {"valu": [["vbroadcast", 24, 4], ["vbroadcast", 32, 5]]},
        {"valu": [["multiply_add", 40, 80, 8, 16], ["multiply_add", 48, 24, 80, 32]]},
        {"alu": [["^", 56 + lane, 40 + lane, 48 + lane] for lane in range(8)]},
        {"store": [["vstore", 1, 56]]},
    ]
    return {"instrs": tape, "forest_height": 2, "rounds": 1, "batch_size": 8}


def test_split_join_uses_exact_paired_versions():
    original = kernel_with_split_join()
    report, = census(original)
    assert report["coefficient_pairs"] == ((2, 3), (4, 5))
    assert report["join_engines"] == {"alu": 1}
    assert report["private_producers"] == {"valu": 4, "load": 4}
    witness, result = materialize(original)
    assert result["arithmetic_lane_delta"] == -18
    assert result["ordered_memory_equivalence"] == "PROVED"
    assert compare(original["instrs"], witness["instrs"], initial_scratch_zero=True) == "PROVED"


def test_rejects_other_readers_and_mismatched_input_versions():
    original = kernel_with_split_join()
    other_reader = deepcopy(original)
    other_reader["instrs"][5]["alu"].append(["+", 70, 40, 48])
    assert census(other_reader) == []

    different_version = deepcopy(original)
    same_tick = different_version["instrs"][4]["valu"]
    second_arm = same_tick.pop()
    same_tick.append(["vbroadcast", 80, 2])
    different_version["instrs"].insert(5, {"valu": [second_arm]})
    assert census(different_version) == []


def test_ordered_proof_must_cover_each_header_independently():
    pending_pointer = {"load": [["const", 1, 4], ["const", 2, 20]]}
    before = [
        pending_pointer,
        {"load": [["load", 3, 1]]},
        {"store": [["store", 2, 3]]},
    ]
    after = [
        pending_pointer,
        {"load": [["load", 3, 1], ["const", 4, 7]]},
        {"store": [["store", 2, 4]]},
    ]
    assert compare(before, after) == "UNKNOWN"
    assert compare(before, after, header=[16, 2047, 256, 10, 7, 2054, 2310]) == "PROVED"
    assert compare(before, after, header=[16, 2047, 256, 10, 8, 2055, 2311, 2567]) == "UNKNOWN"


def test_retire_shared_coefficient_only_when_surviving_reads_are_scalar():
    original = kernel_with_split_join()
    original["instrs"][5]["alu"].append(["+", 70, 8, 8])
    original["instrs"][6]["store"].append(["store", 2, 70])
    _, shared = materialize(original, forward_scalar_users=True)
    assert shared["forwarded_scalar_operands"] == 2
    assert shared["retired_shared_setup"] == {"valu": 1}
    assert shared["ordered_memory_equivalence"] == "PROVED"

    original["instrs"][5]["valu"] = [["+", 88, 8, 8]]
    _, shared = materialize(original, forward_scalar_users=True)
    assert shared["forwarded_scalar_operands"] == 0
    assert shared["retired_shared_setup"] == {}
