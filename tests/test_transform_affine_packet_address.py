"""The optional affine address rule only consumes exclusive three-bit packet paths."""

import json

import pytest

from kernel_build_args import (
    EMISSION_DEFAULTS,
    TRANSFORM_RULES,
    args_to_build_kwargs,
    build_kernel_with_args,
    emission_options,
)
from scripts.emission_memory_choices import seed_memory_options
from verification.ssa_equivalence import check_temporal_equivalence

RULE = "affine-packet-address"
OPTIONS = {
    "rounds": 5,
    "batch_size": 32,
    "forest_height": 5,
    "index_form": "mirrored",
    "cached_select": "bits-flow",
    "select_bit_source": "path",
    "values_only": True,
    "use_greedy": True,
    "shallow_packet_groups": [2],
}


def build(output, **options):
    return build_kernel_with_args(**(OPTIONS | options), output_json=str(output), verbose=False)


def test_partial_and_full_coverage_preserve_outputs(tmp_path):
    baseline = tmp_path / "baseline.json"
    build(baseline)
    for limit, expected in [(None, 2), (1, 1)]:
        rewrite = tmp_path / f"rewrite-{limit}.json"
        _, stats = build(rewrite, transform=[RULE], affine_packet_limit=limit)
        assert dict(stats["transform_sites"])[RULE] == expected
        results = check_temporal_equivalence(
            json.loads(baseline.read_text()),
            json.loads(rewrite.read_text()),
            shape=(5, 32, 5),
            values_only=True,
            timeout_ms=5_000,
        )
        assert all(result.ok for result in results)


def test_zero_limit_preserves_original_and_used_path_is_refused(tmp_path):
    original, _ = build(tmp_path / "original.json")
    unchanged, stats = build(tmp_path / "zero.json", transform=[RULE], affine_packet_limit=0)
    assert unchanged == original
    assert dict(stats["transform_sites"])[RULE] == 0
    _, stats = build(tmp_path / "indices.json", transform=[RULE], values_only=False)
    assert dict(stats["transform_sites"])[RULE] == 0


def test_gated_affine_select_choice_replays(tmp_path):
    from scheduler_rs import build_tick_tock_kernel_ssa

    from tests.test_tree_resident_records import _replay_values
    from verification.kernel_dataflow import check, format_report

    output = tmp_path / "gated.json"
    options = OPTIONS | {"transform": [RULE]}
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(**options, output_json=str(output)) | {"verbose": False}),
        _select_choice_forms=True,
    )
    assert dict(stats["transform_sites"])[RULE] == 2
    sched = json.loads(output.read_text())
    assert any(
        op["opcode"] == "select_choice"
        and op.get("select_fma_slot_offset") == 0
        and (op.get("source_info") or {}).get("round") == 3
        for op in sched["ssa_ops"]
    )
    report = check(instructions, sched)
    assert report.ok, format_report(report)
    _replay_values(instructions, options)


def test_plan_limit_and_cli_override():
    plan = {
        "access": ["bits", "bits-flow", "bits-flow", "gather", "gather"],
        "transform": [RULE],
        "affine_packet_limit": 1,
    }
    options = {key: value for key, value in OPTIONS.items() if key != "cached_select"}
    options["emission_plan"] = plan
    assert emission_options(options.get)["affine_packet_limit"] == 1
    assert seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES) == {
        "transform": [RULE],
        "affine_packet_limit": 1,
    }
    assert emission_options((options | {"affine_packet_limit": 0}).get)["affine_packet_limit"] == 0
    with pytest.raises(ValueError, match="affine_packet_limit"):
        emission_options((options | {"affine_packet_limit": -1}).get)
    with pytest.raises(ValueError, match="affine_packet_limit"):
        emission_options((OPTIONS | {"affine_packet_limit": 1}).get)
