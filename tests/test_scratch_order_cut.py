import pytest

from scripts.kernel_lift import scratch_edges
from scripts.research.scratch_order_cut import check, decode, tape_key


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
