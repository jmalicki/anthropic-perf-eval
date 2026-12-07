"""Exercise strictly ordered packet bank writes through the normal builder."""

from collections import Counter
import json

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _options, _replay
from verification.kernel_dataflow import check


def records(raw, bank_users):
    first = {
        "depth": 3,
        "offset": 0,
        "fields": [6, 4, 5],
        "stride": 8,
        "users": [0, 1, 2],
        "anchor": {"field": 0, "target_depth": 5, "raw_tree": raw, "per_descendant": True},
    }
    if bank_users:
        first["anchor_banks"] = [{"offset": 0, "users": bank_users}]
    if raw:
        return [first]
    target = {"depth": 5, "offset": 72, "fields": [2, 0, 1], "users": [0, 1, 2], "lookup": "anchor"}
    return [first, target]


def run(options, packets, path):
    args = args_to_build_kwargs(**options, packet_records=packets, output_json=str(path))
    tape, stats = build_tick_tock_kernel_ssa(**(args | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay(tape, options, path_depth=5)
    graph = json.loads(path.read_bytes())
    result = check(tape, graph)
    assert result.ok, result.findings[:1]
    return tape, stats, graph


def emitted(graph, group, round_id):
    return [
        op
        for op in graph["ssa_ops"]
        if op["source_info"]["group"] == group
        and op["source_info"]["round"] == round_id
        and op["source_info"]["phase"] == "tree_access"
    ]


def shape(graph, group, round_id):
    return Counter((op["engine"], op["opcode"]) for op in emitted(graph, group, round_id))


@pytest.mark.parametrize("raw", [True, False])
def test_paired_anchor_stores_keep_normal_fallback(raw, tmp_path):
    options = _options(3, 96 if raw else 176)
    _, _, ordinary = run(options, records(raw, []), tmp_path / "ordinary.json")
    _, _, paired = run(options, records(raw, [0, 1]), tmp_path / "paired.json")
    previous_reload = None
    for group in (0, 1):
        producer = shape(paired, group, 3)
        consumer = shape(paired, group, 5)
        assert producer["load", "vload"] == 12
        assert producer["alu", "+"] == 16
        assert consumer["store", "vstore"] == 8
        assert consumer["store", "store"] == 16
        assert consumer["flow", "vselect"] == 3
        stage = emitted(paired, group, 5)
        wide = [op for op in stage if op["opcode"] == "vstore"]
        for primary, alternate in zip(wide[::2], wide[1::2], strict=True):
            assert {"source": primary["id"], "kind": "waw", "latency": 1} in alternate["mem_deps"]
        assert all(a["cycle"] < b["cycle"] for a, b in zip(wide, wide[1:]))
        if previous_reload is not None:
            assert previous_reload <= wide[0]["cycle"]
        reload = next(op for op in stage if op["opcode"] == "vload")
        assert wide[-1]["cycle"] < reload["cycle"]
        previous_reload = reload["cycle"]
    for round_id in (3, 5):
        assert shape(paired, 2, round_id) == shape(ordinary, 2, round_id)


def test_paired_anchor_stores_reject_short_second_window():
    options = _options(3, 64)
    kwargs = args_to_build_kwargs(**options, packet_records=records(True, [0]))
    with pytest.raises(ValueError, match="both packet read windows in Indices"):
        build_tick_tock_kernel_ssa(**kwargs)


@pytest.mark.parametrize("reverse_rows", [False, True])
def test_legacy_half_anchor_bank_keeps_its_source_reads(reverse_rows, tmp_path):
    packets = records(False, [0])
    packets[0]["fields"] = [4, 2, 3]
    packets[0]["anchor"] = {"field": 0, "target_depth": 5, "half_anchors": True}
    packets[1]["reverse_rows"] = reverse_rows
    _, _, graph = run(_options(3, 176), packets, tmp_path / "half.json")
    assert shape(graph, 0, 3)["load", "vload"] == 8
    consumer = shape(graph, 0, 5)
    assert consumer["store", "vstore"] == 4
    assert consumer["store", "store"] == 8
    assert consumer["valu", "multiply_add"] == 1
