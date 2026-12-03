"""Exercise real native group masks and the provider table's shared charge."""

import json

import pytest

from scripts.emission_group_record_choices import discover, candidate
from scripts.emission_record_choices import verify
from scripts.emission_structure import Context
from solver.count_bounds.providers import validate_cover
from solver.count_bounds.record_layouts import choose, plans


def options():
    return dict(
        rounds=7,
        forest_height=6,
        batch_size=136,
        values_only=True,
        index_form="mirrored",
        execution_contract="graded",
        use_greedy=True,
        greedy_priority="wavefront",
        greedy_barriers="none",
    )


@pytest.mark.deep
def test_mirrored_and_anchor_groups_share_one_native_table(tmp_path):
    from kernel_build_args import build_kernel_with_args
    from verification.ssa_equivalence import check_temporal_equivalence, format_result

    control = options()
    problem, recipes, scope = discover(None, rows=None, options=control)
    chosen = choose(problem, tie_limit=4)
    assert chosen["status"] == "OPTIMAL"
    assert scope["record_depth"] == 3
    assert len(problem.setups) == 1 and "record-tables" not in problem.baseline

    cover = (
        "record-tables",
        "lookup:0:mirrored",
        "lookup:2:anchor",
        "lookup:4:mirrored",
        *(name for name in problem.baseline if name not in {"lookup:0:native", "lookup:2:native", "lookup:4:native"}),
    )
    validate_cover(problem, cover)
    trial, records = candidate(cover, recipes, None, control)
    ctx = Context(rounds=7, batch_size=136, forest_height=6)
    original_path, mixed_path = tmp_path / "original.json", tmp_path / "mixed.json"
    native, _ = build_kernel_with_args(**control, output_json=str(original_path), verbose=False)
    mixed, stats = build_kernel_with_args(**trial, output_json=str(mixed_path), verbose=False)
    assert not stats["budget_exceeded"] and mixed != native
    measurement = verify(mixed_path, None, records, mixed, ctx, trial)
    assert measurement["cycles"] > 0
    assert measurement["samples"]
    original, rebuilt = (json.loads(path.read_text()) for path in (original_path, mixed_path))
    assert (
        sum(
            op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "load_data"
            for op in rebuilt["ssa_ops"]
        )
        == 16
    )
    for result in check_temporal_equivalence(original, rebuilt, values_only=True):
        assert result.ok, format_result(result, "native", "mixed record")


def test_record_lookup_rejects_anchor_from_nonuser():
    from kernel_build_args import build_kernel_with_args

    first, second = dict(plans(3, 136))["anchored/anchor"]
    records = [first | {"users": [0]}, second | {"users": [1], "anchor_users": [1]}]
    with pytest.raises(ValueError, match="no incoming anchor for a selected group"):
        build_kernel_with_args(**options(), packet_records=records, verbose=False)


def test_native_fallback_group_can_use_encoded_gather(tmp_path):
    from kernel_build_args import build_kernel_with_args
    from scripts.emission_encoded_gather_choices import unplaced_graph
    from solver.count_bounds.replay import simulate_samples

    control = options()
    row = ["gather"] * 17
    record = {"depth": 3, "offset": 0, "fields": [0, 1, 2], "users": [0]}
    mixed = control | {
        "packet_records": [record],
        "encoded_gather_depth": 3,
        "emission_plan": [["bits"] * 17] + [row] * 6,
    }
    graph = unplaced_graph(mixed, tmp_path / "fallback.json")
    raw_sites = graph["raw_gather_consumers"]
    assert [3, 3, 0] not in raw_sites
    assert [3, 3, 1] in raw_sites
    instrs, stats = build_kernel_with_args(**mixed, verbose=False)
    assert not stats["budget_exceeded"]
    measurement = simulate_samples(dict(instrs=instrs, rounds=7, batch_size=136, forest_height=6, values_only=True))
    assert measurement["cycles"] > 0
