"""Pooled reallocation with lifted memory edges (`pooled_physical_record --lift-memory`) and the
window-lane indicator (`scripts/research/window_lanes.py`).

Shallow: a small greedy kernel (height 3, batch 16, 2 rounds, graded execution contract, built in
about a second) is reallocated with lifted memory edges and, separately, with a memory receipt
written from the same lift. Both runs must emit the same kernel, so the lifted mode is the receipt
mode with the receipt derived instead of read. Each run replays the output symbolically against
the source on both header layouts and samples 64 seeds per layout (inside the tool). The full-size
check (the 881 c6 tape to 880) is in tests/test_880_pin.py (deep tier).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.research import pooled_physical_record
from scripts.research.constant_issue_repair import instruction_digest, lift_source, read_json
from scripts.research.window_lanes import LANES_PER_CYCLE, window_lanes

ROOT = Path(__file__).resolve().parents[1]


def run(args):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, f"{args}:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    return result


@pytest.fixture(scope="module")
def small_kernel(tmp_path_factory):
    out = tmp_path_factory.mktemp("small")
    kernel = out / "kernel.json"
    run(
        [
            sys.executable,
            "generate_ssa_kernel.py",
            "--use-greedy",
            "--forest-height",
            "3",
            "--batch-size",
            "16",
            "--rounds",
            "2",
            "--execution-contract",
            "graded",
            "--validate",
            "--save-kernel",
            str(kernel),
            "--output-json",
            str(out / "schedule.json"),
            "-q",
        ]
    )
    return kernel


def pooled(*args):
    return run([sys.executable, "-m", "scripts.research.pooled_physical_record", *map(str, args)])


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


@pytest.mark.parametrize(
    "argv, message",
    [
        (["src.json", "out"], "memory receipt"),
        (["src.json", "memory.json", "out", "--lift-memory"], "replaces the memory receipt"),
        (["src.json", "out", "--lift-memory", "--audit-memory"], "nothing to check"),
    ],
)
def test_memory_source_arguments_are_exclusive(monkeypatch, capsys, argv, message):
    monkeypatch.setattr(sys, "argv", ["pooled_physical_record", *argv])
    with pytest.raises(SystemExit) as stop:
        pooled_physical_record.main()
    assert stop.value.code == 2
    assert message in capsys.readouterr().err


def test_lifted_memory_equals_a_receipt_of_the_same_lift(small_kernel, tmp_path):
    source = read_json(small_kernel)
    lifted = tmp_path / "lifted"
    pooled(small_kernel, lifted, "--lift-memory")
    lifted_receipt = json.loads((lifted / "receipt.json").read_text())

    memory = lift_source(source)[1].memory
    receipt = tmp_path / "memory.json"
    receipt.write_text(
        json.dumps(
            {
                "layouts": [7, 8],
                "source_sha256": instruction_digest(source["instrs"]),
                "memory": sorted([src, dst, lag] for (src, dst), lag in memory.items()),
            }
        )
    )
    saved = tmp_path / "saved"
    pooled(small_kernel, receipt, saved, "--audit-memory")
    saved_receipt = json.loads((saved / "receipt.json").read_text())

    assert (lifted / "kernel.json").read_bytes() == (saved / "kernel.json").read_bytes()
    assert (lifted / "clocks.json").read_bytes() == (saved / "clocks.json").read_bytes()
    assert lifted_receipt["memory_source"] == pooled_physical_record.LIFTED
    assert saved_receipt["memory_source"] == "both-header physical alias graph"
    assert "window_lanes" not in saved_receipt  # the receipt mode's output is unchanged
    for key in ("cycles", "ordered_sha256", "source_ordered_sha256", "memory_rows", "issues"):
        assert lifted_receipt[key] == saved_receipt[key], key
    assert lifted_receipt["symbolic_memory_equal"] is True
    assert lifted_receipt["cycles"] <= len(source["instrs"])
    assert lifted_receipt["window_lanes"]["source"] == window_lanes(source["instrs"])
    assert lifted_receipt["window_lanes"]["result"]["rows"] == lifted_receipt["cycles"]
