"""Chain part C (docs/research/chain-layout-plan.md): depth-5 records placed around their
depth-3 grandparent record, reached by FMA(select(b3, s1, s0), lazy | !1, p3) with no loaded
pointer (R38, R31). The D3 table is padded to a 4-word stride (stage 1)."""

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_tree_resident_records import _graded_options, _replay_values

STRIDES = [-64, 32]  # b3 = 0 (right): +128 / +64; b3 = 1 (left): -64 / -32 around p3


def _records(strides=STRIDES, offset=64):
    shallow = {"depth": 3, "offset": offset, "fields": [2, 0, 1], "stride": 4}
    deep = {
        "depth": 5,
        "offset": 0,
        "fields": [2, 0, 1],
        "bilinear": {"strides": strides, "source_offset": offset, "source_stride": 4},
    }
    return [shallow, deep]


def _options(**extra):
    return _graded_options() | {"batch_size": 256, "packet_records": _records()} | extra


@pytest.mark.parametrize("overlap,digit_flow", [(False, False), (True, False), (True, True)])
def test_bilinear_records_replay(overlap, digit_flow, tmp_path):
    """The bilinear kernel is PROVED by the dataflow replay (its address bound needs the
    ValueSets rule for x | c) and replays the reference values."""
    import json

    from verification.kernel_dataflow import check, format_report

    options = _options()
    options["packet_records"][1]["digit_flow"] = digit_flow
    if overlap:
        options["packet_strided_selects"] = [[r, g, 2] for r in (4, 6) for g in range(32)]
    out = tmp_path / "sched.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    schedule = json.loads(out.read_text())
    if digit_flow:
        digit_choices = [
            op
            for op in schedule["ssa_ops"]
            if op["opcode"] == "select_choice" and (op.get("region") or {}).get("round") == 5
        ]
        # Each group offers both a step select and a signed low-digit select.
        assert len(digit_choices) == 2 * options["batch_size"] // 8
    report = check(instructions, schedule)
    assert report.ok, format_report(report)
    _replay_values(instructions, options)


def test_rejects_overlapping_placement():
    options = _options(packet_records=_records(strides=[4, 4]))
    with pytest.raises(ValueError, match="bilinear packet record at depth 5"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_rejects_a_block_shared_with_the_grandparent_table():
    # At D3 offset 68 these strides keep every word disjoint, but a stored 8-word block of
    # D5 records also covers D3 words (its zero lanes would overwrite them).
    options = _options(packet_records=_records(strides=[-76, 32], offset=68))
    with pytest.raises(ValueError, match="bilinear packet record at depth 5"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_rejects_overlap_with_a_record_leasing_input_storage():
    # The leased D7 record uses the same index base as D3 and D5. Its first block at 96
    # is after the D3 table, but its storage extends through blocks written by D5.
    records = _records() + [{"depth": 7, "offset": 96, "fields": [2, 0, 1], "lease_values": True}]
    options = _options(forest_height=8, rounds=9, packet_records=records)
    with pytest.raises(ValueError, match="a stored block would overwrite another record table"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options), emit_only=True)


def test_rejects_linear_carry_from_a_bilinear_record():
    prefix = [32 if r == 7 else 0 for r in range(9)]
    options = _options(
        forest_height=8,
        rounds=9,
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=prefix,
        packet_address_reuse_prefix=prefix,
    )
    with pytest.raises(ValueError, match="packet_address_reuse_prefix.*linear"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options), emit_only=True)


def test_rejects_linear_carry_into_a_bilinear_record():
    shallow, deep = _records()
    shallow["stride"] = deep["bilinear"]["source_stride"] = 3
    options = _options(packet_records=[shallow, deep], packet_address_reuse_prefix=[0, 0, 0, 0, 0, 32, 0])
    with pytest.raises(ValueError, match="packet_address_reuse_prefix.*linear"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options), emit_only=True)


def test_reuses_the_linear_ancestor_through_a_bilinear_record(tmp_path):
    import json

    from scripts.research.r5_signed_address import census, region
    from verification.kernel_dataflow import check, format_report

    shallow, deep = _records(strides=[24, -24], offset=48)
    shallow["stride"] = deep["bilinear"]["source_stride"] = 3
    deep["digit_flow"] = True
    records = [shallow, deep, {"depth": 7, "offset": 120, "fields": [2, 0, 1], "lease_values": True}]
    options = _options(
        forest_height=8,
        rounds=9,
        packet_records=records,
        packet_address_reuse_prefix=[0, 0, 0, 0, 0, 0, 0, 32, 0],
        packet_address_full_bias_sites=[[7, group] for group in range(8)],
    )
    output = tmp_path / "schedule.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(output), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    schedule = json.loads(output.read_text())
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    routes = census(schedule)[7]
    assert len(routes) == 32
    for route in routes:
        assert route["address_ops"]["multiply_add"] == (3 if route["group"] < 8 else 4)
        (ancestor,) = route["input_producers"]["multiply_add"]
        assert region(ops[ancestor]) == (3, route["group"], "tree_access:gather")
    report = check(instructions, schedule)
    assert report.ok, format_report(report)
    _replay_values(instructions, options)


def test_rejects_bilinear_blocks_overlapping_encoded_gather_values():
    shallow, deep = _records(strides=[-96, 32], offset=128)
    shallow["lease_values"] = deep["lease_values"] = True
    # The nominal D5 offset is beyond the encoded values band [256, 384), but some
    # bilinear records are near 320 and their setup overwrites the encoded nodes.
    deep["offset"] = 400
    options = _options(forest_height=8, rounds=9, packet_records=[shallow, deep], encoded_gather_depth=7)
    with pytest.raises(ValueError, match="encoded gather values overlap the packet record input lease"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options), emit_only=True)
