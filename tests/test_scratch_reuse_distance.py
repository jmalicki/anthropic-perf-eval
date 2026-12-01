import pytest

from scripts.research.scratch_reuse_distance import rename, trace


def test_recolor_honors_simultaneous_reads_and_preserves_every_version():
    code = [
        {"valu": [["vbroadcast", 8, 0]]},
        {"store": [["vstore", 1, 8]], "valu": [["vbroadcast", 8, 2]]},
        {"store": [["vstore", 1, 8]]},
    ]
    out, result = rename({"instrs": code}, 40)
    assert result["moves"] >= 1
    assert trace(code)[-1] == trace(out["instrs"])[-1]
    with pytest.raises(ValueError, match="accommodate"):
        rename({"instrs": code}, 7)


def test_mixed_lane_reader_keeps_its_contributors_together():
    code = [
        {"valu": [["vbroadcast", 8, 0]]},
        {"alu": [["+", 9, 1, 2]]},
        {"store": [["vstore", 3, 8]]},
    ]
    out, result = rename({"instrs": code}, 32)
    assert result["eligible_vectors"] == 0 and out["instrs"] == code
