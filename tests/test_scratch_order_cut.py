import pytest

from scripts.kernel_lift import scratch_edges
from scripts.research.scratch_order_cut import check, decode, packed_store_cut, tape_key


def test_two_bundles_exceed_one_bundle_of_joint_arithmetic():
    code = [{"valu": [["^", offset + 8 * i, 128, 136] for i in range(4)]} for offset in (0, 32)]
    assert check(code, 1, 0, 1)["excess"] == 4
    assert check(code, 2, 0, 2)["excess"] == -56


def test_same_cycle_read_before_write_has_zero_lag():
    code = [{"alu": [["+", 1, 2, 3], ["^", 2, 4, 5]]}, {"store": [["store", 0, 2]]}]
    edges, raw = scratch_edges(decode(code))
    assert edges[0, 1] == 0 and (0, 1) not in raw
    assert edges[1, 2] == 1 and (1, 2) in raw
    with pytest.raises(ValueError, match="actual zero-lag"):
        check(code, 2, 0, 2, support={"tape_sha256": tape_key(code), "war": [[1, 2]]})
    with pytest.raises(ValueError, match="different atom enumeration"):
        check(code, 2, 0, 2, support={"tape_sha256": "unrelated", "war": []})


def test_four_spare_lanes_defer_an_indivisible_fma_and_three_store_consumers():
    sources = range(8, 56, 8)
    code = [
        {
            "valu": [["multiply_add", dest, 240, 248, 256] for dest in sources],
            "alu": [["+", dest, 260, 261] for dest in range(56, 64)],
        },
        {"valu": [["^", dest + 64, dest, 256] for dest in sources], "flow": [["vselect", 120, 56, 240, 248]]},
        {"valu": [["^", dest + 128, dest + 64, 256] for dest in sources], "flow": [["vselect", 184, 120, 240, 248]]},
        {"valu": [["multiply_add", 192, 240, 248, 256]]},
        {"store": [["vstore", 261, 192], ["vstore", 262, 192]]},
        {"store": [["vstore", 263, 192]]},
    ]
    cut = packed_store_cut(code, 3, 0, 1)
    assert (cut["lane_demand"], cut["lane_capacity"]) == (56, 60)
    assert len(cut["deferred_arithmetic"]) == 1
    assert len(cut["final_store_atoms"]) == 3 and cut["excluded"]
    assert not packed_store_cut(code, len(code), 0, 1)["excluded"]
