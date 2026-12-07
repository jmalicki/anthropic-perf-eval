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


@pytest.mark.parametrize(("overlap", "reverse_rows"), [(False, False), (True, False), (False, True)])
def test_bilinear_records_replay(overlap, reverse_rows, tmp_path):
    """The bilinear kernel is PROVED by the dataflow replay (its address bound needs the
    ValueSets rule for x | c) and replays the reference values."""
    import json

    from verification.kernel_dataflow import check, format_report

    records = _records()
    records[0]["reverse_rows"] = reverse_rows
    options = _options(packet_records=records)
    if overlap:
        options["packet_strided_selects"] = [[r, g, 2] for r in (4, 6) for g in range(32)]
    out = tmp_path / "sched.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    report = check(instructions, json.load(open(out)))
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


@pytest.mark.parametrize(("depth", "batch"), [(3, 168), (4, 328)])
def test_native_signed_product_parent_discovery_and_replay(tmp_path, depth, batch):
    import json
    from types import SimpleNamespace

    from scripts.emission_record_choices import verify
    from solver.count_bounds.record_layouts import propose

    options = _options(
        packet_records=None,
        forest_height=depth + 3,
        batch_size=batch,
        rounds=depth + 4,
        select_bit_source="path",
        greedy_barriers="none",
        greedy_groups_in_flight=8,
    )
    _, recipes = propose(options, depth_filter=depth)[depth]
    assert "native" in recipes and "relative/parent-cursor" in recipes
    records = recipes["signed-product/parent-cursor"]["packet_records"]
    assert records[1]["bilinear"]["source_signed_product"] == records[0]["signed_product"]

    out = tmp_path / "schedule.json"
    trial = options | {"packet_records": records}
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **trial) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    ctx = SimpleNamespace(forest_height=depth + 3, n_groups=batch // 8, rounds=depth + 4)
    result = verify(out, None, records, instructions, ctx, trial)
    assert result["samples"]

    malformed = json.loads(json.dumps(records))
    malformed[1]["bilinear"]["source_signed_product"]["pitch"] += 8
    with pytest.raises(ValueError, match="signed-product parent|source geometry"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**(options | {"packet_records": malformed})), emit_only=True)

    for option in ("reverse_rows", "unit_carry"):
        incompatible = json.loads(json.dumps(records))
        incompatible[0][option] = True
        with pytest.raises(ValueError, match="reverse_rows needs a linear record|signed-product parent"):
            build_tick_tock_kernel_ssa(
                **args_to_build_kwargs(**(options | {"packet_records": incompatible})), emit_only=True
            )


def test_terminal_scratch_rejects_scattered_signed_product_rows():
    from solver.count_bounds.record_layouts import propose

    options = _options(
        packet_records=None,
        forest_height=6,
        batch_size=168,
        rounds=12,
        select_bit_source="path",
        greedy_barriers="none",
        greedy_groups_in_flight=8,
    )
    _, recipes = propose(options, depth_filter=3)[3]
    records = recipes["signed-product/parent-cursor"]["packet_records"]
    trial = options | {"packet_records": records}
    kwargs = args_to_build_kwargs(**trial) | {"verbose": False}
    instructions, stats = build_tick_tock_kernel_ssa(**kwargs)
    assert not stats["budget_exceeded"]
    _replay_values(instructions, trial)
    with pytest.raises(ValueError, match="shallow scratch selection needs a terminal packed"):
        build_tick_tock_kernel_ssa(**kwargs, emit_only=True, _shallow_scratch_groups=[0])


def test_bilinear_selects_the_low_signed_digit(tmp_path):
    """The signed digit can reuse the low bit while strided readers still need it."""
    import json

    from verification.kernel_dataflow import check, format_report

    records = _records()
    records[1]["digit_flow"] = True
    options = _options(packet_records=records, packet_strided_selects=[[r, g, 2] for r in (4, 6) for g in range(32)])
    out = tmp_path / "schedule.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    schedule = json.loads(out.read_text())
    digit_choices = [
        op
        for op in schedule["ssa_ops"]
        if op["opcode"] == "select_choice" and (op.get("region") or {}).get("round") == 5
    ]
    # Each group offers a step select and a signed low-digit select.
    assert len(digit_choices) == 2 * options["batch_size"] // 8
    report = check(instructions, schedule)
    assert report.ok, format_report(report)
    _replay_values(instructions, options)
