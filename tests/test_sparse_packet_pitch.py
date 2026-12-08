"""Sparse physical packet rows in the ordinary mirrored compiler."""

import json

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _replay
from tests.test_tree_resident_records import _replay_values
from verification.kernel_dataflow import check, format_report


def sparse_packet_options(*, tree_target=False, pitch=20, carry_r7=True):
    d3 = {"depth": 3, "offset": 240, "fields": [2, 0, 1], "lease_values": True}
    if pitch is not None:
        d3["pitch"] = pitch
    d5 = {"depth": 5, "offset": 80, "fields": [2, 0, 1], "stride": 5, "lease_values": True}
    records = [d3, d5]
    if tree_target:
        d5["anchor"] = {"field": 3, "target_depth": 7, "half_anchors": True}
        records.append({"depth": 7, "offset": 0, "fields": [2, 0, 1], "tree_resident": 127})
    return {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "use_greedy": True,
        "greedy_priority": "wavefront",
        "index_form": "mirrored",
        "values_only": True,
        "use_git_sha": False,
        "execution_contract": "graded",
        "memory_contract": "graded" if tree_target else "frame-preserving",
        "cached_select": "bits",
        "tree_reduce_max_depth": 2,
        "greedy_barriers": "none",
        "greedy_stagger_cycles": 9,
        "greedy_groups_in_flight": 8,
        "pressure_inflation_threshold": 0.95,
        "packet_records": records,
        "packet_address_reuse_prefix": [
            32 if r == 5 or (tree_target and carry_r7 and r == 7) else 0 for r in range(16)
        ],
        "packet_strided_selects": [
            [r, g, 2] for r in ((4, 6, 8, 15) if tree_target else (4, 6, 15)) for g in range(32)
        ],
    }


@pytest.mark.parametrize("tree_target", [False, True])
def test_native_sparse_pitch_schedules_and_replays(tree_target, tmp_path):
    options = sparse_packet_options(tree_target=tree_target)
    schedule = tmp_path / "sparse.json"
    kwargs = args_to_build_kwargs(**options, output_json=str(schedule))
    instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    assert not stats["budget_exceeded"]
    report = check(instructions, json.loads(schedule.read_bytes()))
    assert report.ok, format_report(report)
    if tree_target:
        _replay_values(instructions, options)
    else:
        _replay(instructions, options, path_depth=8)


@pytest.mark.parametrize(
    ("d3", "d5", "reason"),
    [
        ({"pitch": 3}, {}, "pitch greater than its row width"),
        ({"pitch": 39}, {}, "full read windows leave the input lease"),
        ({"reverse_rows": True}, {}, "sparse packet pitch needs a mirrored input table"),
        ({}, {"signed_product": {"pitch": 32, "strides": [-8, 8]}}, "without a second bank layout"),
        ({"offset": 241}, {"offset": 81}, "packet records overlap"),
    ],
)
def test_sparse_packet_rejects_bad_width_and_write_footprints(d3, d5, reason, tmp_path):
    options = sparse_packet_options()
    options["packet_records"][0].update(d3)
    options["packet_records"][1].update(d5)
    kwargs = args_to_build_kwargs(**options, output_json=str(tmp_path / "ssa.json"))
    with pytest.raises(ValueError, match=reason):
        build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))


def test_sparse_packet_rejects_shallow_scratch_readout(tmp_path):
    # The terminal scratch readout indexes the setup lanes as dense rows; a
    # sparse table's setup blocks carry padding lanes between rows.
    options = {
        "forest_height": 4,
        "batch_size": 256,
        "rounds": 10,
        "index_form": "mirrored",
        "values_only": True,
        "select_bit_source": "path",
        "use_greedy": True,
        "execution_contract": "graded",
        "packet_records": [{"depth": 3, "offset": 0, "fields": [2, 0, 1], "pitch": 20}],
    }
    kwargs = args_to_build_kwargs(**options, output_json=str(tmp_path / "ssa.json"), use_git_sha=False)
    with pytest.raises(ValueError, match="shallow scratch selection needs"):
        build_tick_tock_kernel_ssa(
            **(kwargs | {"emit_only": True, "verbose": False}),
            _shallow_scratch_groups=[0],
            _shallow_scratch_fma_leaves=2,
        )
