"""Validate scratch safety of the dual-header dispatch guard."""

import json

import pytest

import problem
from scripts.research.packet_carry_ports import dispatch


@pytest.mark.parametrize("overlapping_header", [7, 8])
@pytest.mark.parametrize(
    "bundle",
    [
        {"alu": [["+", problem.SCRATCH_SIZE - 2, 0, 0]]},
        {"load": [["vload", problem.SCRATCH_SIZE - 8, 0]]},
        {"valu": [["+", 16, problem.SCRATCH_SIZE - 8, 0]]},
    ],
    ids=("scalar-write", "vector-write-lane", "vector-read-lane"),
)
def test_dispatch_refuses_a_guard_scratch_overlap(tmp_path, bundle, overlapping_header):
    for header in (7, 8):
        slot = bundle if header == overlapping_header else {"alu": [["+", 8, 0, 0]]}
        (tmp_path / f"{header}-full0.kernel.json").write_text(json.dumps({"instrs": [slot]}))
    with pytest.raises(ValueError, match="guard would overlap arm scratch"):
        dispatch(tmp_path, 0)
