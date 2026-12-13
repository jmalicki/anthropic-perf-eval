"""Cases for tests/test_pooled_lifted_memory.py, run there in a child pytest.

scripts.research.pooled_physical_record imports scripts.research.constant_issue_repair, which
imports the pip OR-Tools package; that cannot share a process with scheduler_rs (see
tests/test_no_toplevel_ortools.py), so these cases never run in the main suite's process.

A small greedy kernel (height 3, batch 16, 2 rounds, graded execution contract, built in about a
second by a subprocess) is reallocated with lifted memory edges and, separately, with a memory
receipt written from the same lift. Both runs must emit the same kernel, so the lifted mode is the
receipt mode with the receipt derived instead of read. Each run replays the output symbolically
against the source on both header layouts and samples 64 seeds per layout (inside the tool).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.research import pooled_physical_record
from scripts.research.constant_issue_repair import instruction_digest, lift_source, read_json
from scripts.research.window_lanes import window_lanes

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


@pytest.mark.parametrize(
    "argv, memory, lift, audit",
    [
        (["S", "M", "--audit-memory", "O"], "M", False, True),  # the form accepted before --lift-memory
        (["S", "M", "O", "--audit-memory"], "M", False, True),
        (["--audit-memory", "S", "M", "O"], "M", False, True),
        (["S", "M", "O"], "M", False, False),
        (["S", "O", "--lift-memory"], None, True, False),
        (["S", "--lift-memory", "O"], None, True, False),
    ],
)
def test_receipt_and_lifted_forms_parse_with_flags_anywhere(argv, memory, lift, audit):
    args = pooled_physical_record.parse(pooled_physical_record.build_parser(), argv)
    assert args.source == Path("S")
    assert args.memory == (None if memory is None else Path(memory))
    assert args.output == Path("O")
    assert (args.lift_memory, args.audit_memory) == (lift, audit)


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
