import pytest

from scripts.research.literal_lane_choices import materialize
from upstream.tests.frozen_problem import CoreState, DebugInfo, Machine


def snapshots(kernel, seed):
    machine = Machine([seed] * 64, kernel["instrs"], DebugInfo({}))
    states = []
    while machine.cores[0].state != CoreState.STOPPED:
        machine.run()
        states.append((machine.cycle, machine.cores[0].scratch.copy(), machine.mem.copy()))
    return states


def test_both_scalar_engines_preserve_observed_vector_versions():
    # First epoch has exactly eight usable slots. Pause observes the entire
    # scratch file before the same vector is reused for a different literal.
    kernel = {
        "instrs": [
            {"load": [["const", 1, 17]]},
            {"valu": [["vbroadcast", 8, 1]]},
            {"alu": [["+", 39, 0, 0]]},
            {"store": [["vstore", 0, 8]], "flow": [["pause"]]},
            {"load": [["const", 1, 23]]},
            {"valu": [["vbroadcast", 8, 1]]},
            {"alu": [["+", 39, 0, 0]]},
            {"store": [["vstore", 0, 8]], "flow": [["halt"]]},
        ]
    }
    output, report = materialize(kernel)
    assert report["status"] == "OPTIMAL"
    assert report["removed"] == [(1, 0), (5, 0)]
    assert sum(report["scalar_slots"].values()) == 16
    assert min(report["scalar_slots"].values()) > 0
    assert snapshots(output, 91) == snapshots(kernel, 91)


@pytest.mark.parametrize("idle", [{}, {"debug": []}])
def test_dynamic_input_and_idle_program_counters_are_preserved(idle):
    kernel = {
        "instrs": [
            {"load": [["load", 1, 0], ["const", 2, 31]]},
            idle,
            idle,
            idle,
            {"valu": [["vbroadcast", 8, 1], ["vbroadcast", 16, 2]]},
            {"store": [["vstore", 0, 8], ["vstore", 2, 16]]},
        ]
    }
    output, report = materialize(kernel)
    assert report["status"] == "OPTIMAL"
    assert report["literal_broadcasts"] == 1
    assert report["removed"] == []
    assert output == kernel
