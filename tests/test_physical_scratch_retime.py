"""Exercise the physical compiler stage without loading OR-Tools into the pytest parent."""

import json
from pathlib import Path
import subprocess
import sys


def run_stage(tmp_path, code, name):
    src = tmp_path / f"{name}.json"
    output = tmp_path / f"{name}-out.json"
    src.write_text(json.dumps({"instrs": code, "forest_height": 2, "batch_size": 8, "rounds": 1}))
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.research.retime_scratch", str(src), str(output), "--allow-unsupported"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(output.read_bytes())["instrs"], json.loads(completed.stdout)


def test_reuse_and_incumbent(tmp_path):
    prefix = [{"load": [["const", 0, 99]]}, {"alu": [["+", 8, 0, 0]]}]
    source = prefix + [{"load": [["const", 0, 100]]}, {"alu": [["+", 9, 0, 0]]}]
    result, receipt = run_stage(tmp_path, source, "overlap")
    assert len(result) == receipt["after"] == 2
    assert receipt["before"] == 4
    assert receipt["proof"]["scratch_word_reads"] == 4
    unchanged, receipt = run_stage(tmp_path, prefix, "already-short")
    assert unchanged == prefix
    assert receipt["original"] == receipt["result"]
    padded = [prefix[0], {}, prefix[1]]
    unchanged, receipt = run_stage(tmp_path, padded, "already-short-with-gap")
    assert unchanged == padded


def test_possible_trap_preserves_incumbent(tmp_path):
    source = [{"load": [["const", 1, 99999]]}, {"load": [["load", 2, 1]]}]
    result, receipt = run_stage(tmp_path, source, "trap")
    assert result == source
    assert "in-bounds" in receipt["skipped"]


def test_public_stage_preserves_pauses_and_configured_scratch():
    from types import SimpleNamespace

    from generate_ssa_kernel import retime_physical_scratch

    args = SimpleNamespace(forest_height=2, batch_size=8, rounds=1, scratch_budget_override=16)
    pause = {"flow": [("pause",)]}
    body = [
        {"load": [("const", 0, 99)]},
        {"alu": [("+", 8, 0, 0)]},
        {"load": [("const", 0, 100)]},
        {"alu": [("+", 9, 0, 0)]},
    ]
    result, stage = retime_physical_scratch([pause, *body, pause], args)
    assert result[0] == result[-1] == pause
    assert len(result) == 4
    assert (stage["before"], stage["after"], stage["calendars"]) == (4, 2, 24)
    limited = SimpleNamespace(forest_height=2, batch_size=8, rounds=1, scratch_budget_override=8)
    fallback, stage = retime_physical_scratch(body, limited)
    assert fallback == body
    assert stage is None


def test_overlapping_stores_and_old_memory_load(tmp_path):
    from problem import DebugInfo, Machine

    source = [
        {"load": [["const", 0, 11], ["const", 1, 10]]},
        {"load": [["const", 2, 42], ["const", 3, 99]]},
        {"store": [["store", 1, 2], ["store", 1, 3]], "load": [["load_offset", 7, 0, 1]]},
        {},
        {"alu": [["+", 20, 8, 2]]},
        {},
        {"load": [["load", 9, 1]], "store": [["store", 0, 20]]},
        {},
        {"alu": [["+", 21, 9, 2]]},
        {"store": [["store", 1, 21]]},
    ]
    result, receipt = run_stage(tmp_path, source, "memory-order")
    assert len(result) == 6
    assert receipt["proof"]["memory_order_edges"] == 9
    for size in (7, 8):
        indices, values = size + 7, size + 15
        header = [1, 7, 8, 2, size, indices, values]
        if size == 8:
            header.append(values + 8)
        memory = header + list(range(size, values + 8))
        images = []
        for tape in (source, result):
            machine = Machine(memory.copy(), tape, DebugInfo(scratch_map={}), n_cores=1)
            machine.run()
            images.append(machine.mem)
        assert images[0] == images[1]
        assert images[1][10:12] == [141, 52]
