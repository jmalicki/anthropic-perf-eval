from copy import deepcopy

from scripts.research.frame_issue_repair import retime_arithmetic
from scripts.research.public_880_frame import FramedSchedule, materialize


def test_retime_moves_only_wrapper_issue_before_its_consumer():
    donor = [
        {"alu": [["+", address, 0, 0] for address in range(1, 13)]},
        {},
        {"store": [["store", 0, 60]]},
    ]
    original_donor = deepcopy(donor)
    slot = ["+", 60, 0, 0]
    schedule = FramedSchedule(donor, [{"alu": [slot]}, {}, {}], {}, [])
    assert retime_arithmetic(schedule) == [
        {"engine": "alu", "opcode": "+", "source_donor_cycle": 0, "target_donor_cycle": 1},
    ]
    assert donor == original_donor
    assert materialize(schedule)[1]["alu"] == [slot]
