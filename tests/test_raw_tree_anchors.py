import json

import pytest
from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _options, _replay


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"half_anchors": True},
        {"per_descendant": True},
        {"direct_words": True},
        {"half_anchors": True, "chain_setup_offsets": True},
    ],
)
def test_raw_grandchild_addresses(extra, tmp_path):
    options = _options(3, 136)
    anchor = {"field": 3, "target_depth": 5, "raw_tree": True, **extra}
    record = {"depth": 3, "offset": 0, "fields": [2, 0, 1], "anchor": anchor, "users": [0, 1]}
    graph = tmp_path / "raw.json"
    kwargs = args_to_build_kwargs(**options, packet_records=[record], output_json=str(graph))
    instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay(instructions, options, path_depth=5)
    if extra.get("direct_words"):
        ops = json.loads(graph.read_bytes())["ssa_ops"]
        for group in record["users"]:
            sub = [
                op
                for op in ops
                if op["source_info"]["round"] == 5
                and op["source_info"]["group"] == group
                and op["source_info"]["phase"] == "tree_access"
                and op["opcode"] == "-"
                and op["engine"] == "alu"
            ]
            assert len(sub) == 8


@pytest.mark.parametrize("bad", [{"half_anchors": True}, {"per_descendant": True}])
def test_direct_raw_fields_require_one_pointer(bad):
    options = _options(3, 136)
    anchor = {"field": 3, "target_depth": 5, "raw_tree": True, "direct_words": True, **bad}
    record = {"depth": 3, "offset": 0, "fields": [2, 0, 1], "anchor": anchor}
    kwargs = args_to_build_kwargs(**options, packet_records=[record])
    with pytest.raises(ValueError, match="direct anchor words"):
        build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))


def test_overlapping_child_readout_saves_the_anchor_before_overwrite():
    options = _options(3, 136)
    record = {
        "depth": 3,
        "offset": 0,
        "fields": [2, 0, 1],
        "users": [0, 1],
        "anchor": {"field": 3, "target_depth": 5, "raw_tree": True, "direct_words": True},
    }
    kwargs = args_to_build_kwargs(**options, packet_records=[record], packet_strided_selects=[[4, 0, 2]])
    instructions, _ = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    _replay(instructions, options, path_depth=5)


@pytest.mark.parametrize("parity", [None, 0, 1, 2])
def test_direct_record_anchor_survives_the_selected_scratch_overlaps(parity, tmp_path):
    from verification.kernel_dataflow import check

    options = _options(3, 160)
    records = [
        {"depth": 3, "offset": 0, "fields": [2, 0, 1], "anchor": {"field": 3, "target_depth": 5, "direct_words": True}},
        {"depth": 5, "offset": 32, "fields": [2, 0, 1], "lookup": "anchor", "anchor_users": [0]},
    ]
    graph = tmp_path / "record.json"
    kwargs = args_to_build_kwargs(
        **options,
        packet_records=records,
        packet_strided_selects=[] if parity is None else [[4, 0, parity]],
        output_json=str(graph),
    )
    tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    assert not stats["budget_exceeded"]
    source = json.loads(graph.read_bytes())
    assert check(tape, source).ok
    _replay(tape, options, path_depth=5)
    arithmetic = [
        op
        for op in source["ssa_ops"]
        if op["cycle"] >= 0
        and op["engine"] == "alu"
        and op["opcode"] == "-"
        and (op.get("region") or {}).get("round") == 5
        and (op.get("region") or {}).get("group") == 0
    ]
    assert len(arithmetic) == 8
