from copy import deepcopy

import pytest

from scripts.research.frame_issue_repair import retime_arithmetic
from scripts.research.public_880_frame import FramedSchedule, materialize


@pytest.mark.deep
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


@pytest.mark.deep
def test_infeasible_restricted_repair_moves_cross_engine_producer():
    donor = [
        {},
        {},
        {"alu": [["+", address, 0, 0] for address in range(1, 13)]},
        {"store": [["store", 0, 60]]},
    ]
    original_donor = deepcopy(donor)
    flow = ["add_imm", 59, 0, 7]
    alu = ["+", 60, 59, 0]
    schedule = FramedSchedule(donor, [{}, {"flow": [flow]}, {"alu": [alu]}, {}], {}, [])
    assert retime_arithmetic(schedule) == [
        {"engine": "flow", "opcode": "add_imm", "source_donor_cycle": 1, "target_donor_cycle": 0},
        {"engine": "alu", "opcode": "+", "source_donor_cycle": 2, "target_donor_cycle": 1},
    ]
    assert donor == original_donor
    assert materialize(schedule)[3]["store"] == original_donor[3]["store"]


def test_unknown_repair_does_not_trigger_fallback(monkeypatch):
    from ortools.sat.python import cp_model

    calls = []

    def unknown(*args):
        calls.append(args)
        return cp_model.UNKNOWN

    monkeypatch.setattr(cp_model.CpSolver, "solve", unknown)
    donor = [{"alu": [["+", address, 0, 0] for address in range(1, 13)]}, {}]
    schedule = FramedSchedule(donor, [{"alu": [["+", 60, 0, 0]]}, {}], {}, [])
    unchanged = deepcopy(schedule)
    with pytest.raises(ValueError, match="UNKNOWN"):
        retime_arithmetic(schedule)
    assert len(calls) == 1
    assert schedule == unchanged
