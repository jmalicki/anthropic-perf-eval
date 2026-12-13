"""Pooled reallocation with lifted memory edges (`pooled_physical_record --lift-memory`) and the
window-lane indicator (`scripts/research/window_lanes.py`).

The window-lane cases run here. The pooled reallocation cases import the pip OR-Tools package
(through scripts.research.constant_issue_repair), which cannot share a process with scheduler_rs,
so they run in a child pytest: tests/pooled_lifted_memory_cases.py (pattern of
tests/test_count_bounds.py). The full-size check (the 881 c6 tape to 880) is in
tests/test_880_pin.py (deep tier).
"""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.research.window_lanes import LANES_PER_CYCLE, window_lanes

HERE = Path(__file__).resolve().parent


def test_window_lanes_counts_alu_and_valu_lanes():
    tape = [{"alu": [["+", 1, 2, 3]] * 2}, {"valu": [["+", 8, 16, 24]]}, {"load": [["const", 1, 5]]}]
    tape += [{"valu": [["^", 8, 8, 8]] * 6, "alu": [["+", 1, 1, 1]] * 12}] * 5
    tape += [{"store": [["store", 1, 2]]}, {"flow": [["add_imm", 1, 1, 1]], "debug": [["comment", "x"]]}]
    row = window_lanes(tape, head=3, tail=2)
    assert row["rows"] == 10
    assert row["head_lanes"] == 2 + 8
    assert row["window_lanes"] == 5 * LANES_PER_CYCLE
    assert row["tail_lanes"] == 0
    assert row["lanes"] == 10 + 5 * LANES_PER_CYCLE
    # One cycle shorter, the window [3, 7) has four cycles: the fifth full cycle does not fit.
    assert row["shorter_window_capacity"] == 4 * LANES_PER_CYCLE
    assert row["window_excess"] == LANES_PER_CYCLE


def test_window_lanes_rejects_a_tape_without_a_window():
    with pytest.raises(ValueError, match="no window"):
        window_lanes([{}] * 6, head=3, tail=2)
    with pytest.raises(ValueError, match="non-negative"):
        window_lanes([{}] * 20, head=-1)


def test_pooled_reallocation_cases_in_a_child_process():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(HERE / "pooled_lifted_memory_cases.py"),
            "-q",
            "-rA",
            "-p",
            "no:cacheprovider",
        ],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=1200,
    )
    print(result.stdout[-20000:])
    assert result.returncode == 0, result.stdout[-5000:] + result.stderr[-5000:]
