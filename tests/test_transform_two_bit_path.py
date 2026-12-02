"""Two-bit path selection exposes only live proved index updates."""

import json

import pytest

from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES, build_kernel_with_args, emission_options
from scripts.emission_memory_choices import seed_memory_options
from verification.ssa_equivalence import check_temporal_equivalence

RULE = "two-bit-path"
OPTIONS = {
    "rounds": 5,
    "batch_size": 32,
    "forest_height": 5,
    "index_form": "mirrored",
    "cached_select": "bits-flow",
    "select_bit_source": "path",
    "shallow_packet_groups": [2],
    "use_greedy": True,
    "values_only": True,
}


def build(output, **options):
    return build_kernel_with_args(
        **(OPTIONS | options),
        output_json=str(output),
        verbose=False,
    )


def test_discovery_and_partial_path_selection(tmp_path):
    baseline = tmp_path / "control.json"
    control, _ = build(baseline)
    zero = [0] * 5
    discover, stats = build(tmp_path / "discover.json", transform=[RULE], two_bit_path_prefix=zero)
    assert discover == control
    assert stats["two_bit_path_candidates"] == [(1, 4)]
    assert dict(stats["transform_sites"])[RULE] == 0

    rewritten = tmp_path / "partial.json"
    _, stats = build(rewritten, transform=[RULE], two_bit_path_prefix=[0, 2, 0, 0, 0])
    assert stats["two_bit_path_candidates"] == [(1, 4)]
    assert dict(stats["transform_sites"])[RULE] == 2
    results = check_temporal_equivalence(
        json.loads(baseline.read_text()),
        json.loads(rewritten.read_text()),
        shape=(5, 32, 5),
        values_only=True,
        timeout_ms=5000,
    )
    assert all(result.ok for result in results)


def test_never_materializes_a_dead_path(tmp_path):
    _, stats = build(
        tmp_path / "short.json",
        rounds=3,
        shallow_packet_groups=[],
        transform=[RULE],
    )
    assert stats["two_bit_path_candidates"] == []
    assert dict(stats["transform_sites"])[RULE] == 0


def test_plan_prefix_roundtrip():
    prefix = [0, 2, 0, 0, 0]
    plan = {
        "access": ["bits", "bits-flow", "bits-flow", "gather", "gather"],
        "transform": [RULE],
        "two_bit_path_prefix": prefix,
    }
    options = {key: value for key, value in OPTIONS.items() if key != "cached_select"}
    assert emission_options((options | {"emission_plan": plan}).get)["two_bit_path_prefix"] == prefix
    assert seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES) == {
        "transform": [RULE],
        "two_bit_path_prefix": prefix,
    }
    with pytest.raises(ValueError, match="two_bit_path_prefix"):
        emission_options((options | {"two_bit_path_prefix": prefix}).get)


def test_two_bit_nonzero_proposal_invalidates_graph_scoped_address_forms():
    from scripts.study_two_bit_path import configure

    seed = {"address_forms": {"123": "b"}, "build_options": {"address_forms": {"123": "b"}}}
    assert configure(seed, [0])["build_options"]["address_forms"] == {"123": "b"}
    changed = configure(seed, [1])
    assert changed["address_forms"] is changed["build_options"]["address_forms"] is None
    assert seed["build_options"]["address_forms"] == {"123": "b"}


def test_two_bit_discards_top_level_only_address_forms():
    from scripts.study_two_bit_path import configure

    seed = {"address_forms": {"123": "b"}, "build_options": {}}
    changed = configure(seed, [1])
    assert changed["address_forms"] is changed["build_options"]["address_forms"] is None
    assert configure(seed, [0])["address_forms"] == {"123": "b"}
