"""Shared SelectChoice subtraction must wait for every assembled vector lane."""

import json

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_transform_affine_packet_address import OPTIONS, RULE
from tests.test_tree_resident_records import _replay_values
from verification.kernel_dataflow import check, format_report


@pytest.mark.deep
def test_shared_sub_waits_for_assembled_vectors_in_the_export_and_machine(tmp_path):
    options = OPTIONS | {
        "transform": [RULE],
        "use_greedy": False,
        "select_choice": "fma",
        "cpsat_deterministic_time": 2.0,
        "cpsat_time_limit": 45.0,
    }
    out = tmp_path / "scheduled.json"
    kwargs = args_to_build_kwargs(**options, output_json=str(out), use_git_sha=False)
    kwargs.update(verbose=False, cpsat_tuning_json=json.dumps({"workers": 1}))
    assert kwargs["enable_cse_groups"] is not False
    instructions, _ = build_tick_tock_kernel_ssa(**kwargs)
    sched = json.loads(out.read_text())
    definitions = {op["dest"]: op["cycle"] for op in sched["ssa_ops"] if op.get("dest")}
    lowered_fmas = {
        op["from_select_choice"]: op
        for op in sched["ops"]
        if op["opcode"] == "multiply_add" and "from_select_choice" in op
    }
    shared_subs = [
        op for op in sched["ops"] if op["engine"] == "valu" and op["opcode"] == "-" and "from_select_choice" not in op
    ]

    checked = 0
    for select in sched["ssa_ops"]:
        if select.get("select_fma_vector_ops") != 2 or select["id"] not in lowered_fmas:
            continue
        lanes = [
            lane
            for source in select["srcs"][1:3]
            if f"v{source['VReg']['id']}_v" not in definitions
            for lane in sched["vector_group_lanes"].get(str(source["VReg"]["id"]), ())
        ]
        if not lanes:
            continue
        fma = lowered_fmas[select["id"]]
        sub = max(
            (op for op in shared_subs if op["slot"][1] == fma["slot"][3] and op["cycle"] < fma["cycle"]),
            key=lambda op: op["cycle"],
        )
        assert all(sub["cycle"] > definitions[f"v{lane}_s"] for lane in lanes)
        checked += 1
    assert checked > 0, "the fixture must use a shared subtraction of assembled vector operands"

    report = check(instructions, sched)
    assert report.ok, format_report(report)
    _replay_values(instructions, options)
