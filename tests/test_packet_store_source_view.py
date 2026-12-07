"""The wide store reads two proved packet words from the original scratch loan."""

import json

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa

from tests.test_coupled_child_continuation import coupled_records
from tests.test_packet_records import _options
from tests.test_paired_anchor_stores import emitted, run, shape
from verification.kernel_dataflow import check


def demanded_records(raw, route):
    packets = coupled_records(raw, route)
    packets[0]["anchor_banks"][0]["demanded_views"] = True
    return packets


@pytest.mark.parametrize("raw", [True, False])
def test_demanded_view_removes_eight_shifted_loads(raw, tmp_path):
    options = _options(3, 96 if raw else 176)
    _, _, original = run(options, coupled_records(raw, [0, 1]), tmp_path / "shifted.json")
    tape, _, graph = run(options, demanded_records(raw, [0, 1]), tmp_path / "view.json")
    physical = {op["id"]: op for op in graph["ops"]}
    source_address = graph["vreg_to_addr"]
    for group in (0, 1):
        assert shape(original, group, 3)["load", "vload"] == 16
        assert shape(graph, group, 3)["load", "vload"] == 8
        views = [op for op in emitted(graph, group, 5) if "vstore_view" in op]
        assert [op["vstore_view"] for op in views] == [2, 4] * 4
        for op in views:
            vreg = op["srcs"][1]["VReg"]["id"]
            slot = physical[op["id"]]["slot"]
            assert int(slot[2]) == source_address[f"VReg {{ id: {vreg}, width: Vector }}"] + op["vstore_view"]

    bad_graph = json.loads(json.dumps(graph))
    bad_tape = json.loads(json.dumps(tape))
    previous = next(op for op in bad_graph["ssa_ops"] if "vstore_view" in op)
    out_of_range = next(op for op in bad_graph["ops"] if op["id"] == previous["id"])
    physical_slot = [out_of_range["slot"][0], *map(int, out_of_range["slot"][1:])]
    slots = bad_tape[out_of_range["cycle"]]["store"]
    slots[slots.index(physical_slot)][2] = 1530
    out_of_range["slot"][2] = "1530"
    assert any(finding.kind == "scratch-bounds" for finding in check(bad_tape, bad_graph).findings)

    # Mutating the actual compiled program isolates the padding obligation.
    # Remove the first odd repair (including its SSA counterpart), so the
    # reload can observe a trailing word of one of the wide stores.
    first_repair = next(op for op in emitted(graph, 0, 5) if op["opcode"] == "store")
    repair = physical[first_repair["id"]]
    slot = [repair["slot"][0], *map(int, repair["slot"][1:])]
    changed = json.loads(json.dumps(tape))
    changed[repair["cycle"]]["store"].remove(slot)
    graph["ops"].remove(repair)
    graph["ssa_ops"].remove(first_repair)
    result = check(changed, graph)
    assert any(finding.kind == "view-padding" for finding in result.findings), result.findings[:3]


def test_demanded_view_fits_exact_source_read_lease(tmp_path):
    options = _options(3, 64)
    shifted = args_to_build_kwargs(**options, packet_records=coupled_records(True, [0]))
    with pytest.raises(ValueError, match="both packet read windows in Indices"):
        build_tick_tock_kernel_ssa(**shifted)
    _, _, result = run(options, demanded_records(True, [0]), tmp_path / "exact-lease.json")
    assert shape(result, 0, 3)["load", "vload"] == 8
