"""Whole-kernel native lowering for a certified broadcast reload lease."""

import json

import pytest

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check


@pytest.mark.deep
def test_two_staged_broadcasts_replay_with_a_restored_values_window(tmp_path):
    path = tmp_path / "broadcast-reload.json"
    shape = {"forest_height": 5, "rounds": 3, "batch_size": 16, "values_only": True}
    tape, stats = build_kernel_with_args(
        **shape,
        use_greedy=False,
        no_cse_groups=True,
        cpsat_deterministic_time=2.0,
        cpsat_workers=1,
        cpsat_time_limit=240,
        broadcast_reload_limit=2,
        force_broadcast_reload=True,
        index_form="mirrored",
        greedy_barriers="none",
        execution_contract="graded",
        memory_contract="frame-preserving",
        output_json=str(path),
        verbose=False,
    )
    graph = json.loads(path.read_text())
    assert dict(stats["transform_sites"])["broadcast-reload"] == 2
    by_id = {op["id"]: op for op in graph["ssa_ops"]}
    writes = {op_id for op_id, op in by_id.items() if op["opcode"] == "store"}
    assert len(writes) == 16
    reloads = [
        op
        for op in by_id.values()
        if op["opcode"] == "vload"
        and len({edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == "raw"} & writes) == 8
    ]
    assert len(reloads) == 2
    assert any(
        op["opcode"] == "vstore"
        and {reload["id"] for reload in reloads}
        <= {edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == "war"}
        for op in by_id.values()
    )
    proof = check(tape, graph)
    assert proof.ok, proof.findings[:1]
    assert simulate_samples(shape | {"instrs": tape})["cycles"] == len(tape)
