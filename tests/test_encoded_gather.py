"""Exercise the typed hash/node join and both physical backings on repeated visits."""
import json

import pytest

from kernel_build_args import build_kernel_with_args, emission_options
from solver.count_bounds.replay import simulate
from verification.ssa_equivalence import check_temporal_equivalence


@pytest.mark.parametrize("in_place", [False, True])
def test_encoded_gather_repeated_visit_and_memory_frame(tmp_path, in_place):
    # A four-level tree visits depth three twice in eight rounds.
    options = dict(rounds=8, batch_size=16, forest_height=3, values_only=True,
                   merge_hash_stages=True, use_greedy=True,
                   emission_plan=[["bits", "bits"]] + [["gather", "gather"]] * 3
                                 + [["bits", "bits"]] + [["gather", "gather"]] * 3)
    raw_path = tmp_path / "raw.json"
    build_kernel_with_args(verbose=False, output_json=str(raw_path), **options)
    adjusted_path = tmp_path / "adjusted.json"
    instrs, _ = build_kernel_with_args(verbose=False, output_json=str(adjusted_path),
                                       encoded_gather_depth=3, encoded_gather_in_place=in_place, **options)
    assert simulate(dict(instrs=instrs, rounds=8, batch_size=16, forest_height=3, values_only=True)) > 0
    results = check_temporal_equivalence(json.loads(raw_path.read_text()), json.loads(adjusted_path.read_text()),
                                         values_only=True, shape=(8,16,3))
    assert all(result.ok for result in results)


def test_empty_or_undersized_backing_and_plan_precedence():
    plan = {"access":["bits"], "encoded_gather_depth":4, "encoded_gather_in_place":True}
    assert emission_options({"emission_plan":plan, "rounds":1, "batch_size":8}.get)["encoded_gather_in_place"]
    with pytest.raises(ValueError, match="encoded_gather_depth"):
        build_kernel_with_args(rounds=8,batch_size=8,forest_height=4, encoded_gather_depth=4)
    with pytest.raises(ValueError, match="encoded_gather_in_place"):
        build_kernel_with_args(rounds=4,batch_size=8,forest_height=4, encoded_gather_in_place=True)


def test_reopen_encoded_seed_and_drop_graph_bound_choice_on_other_rows(tmp_path):
    from scripts.emission_encoded_gather_choices import search
    from scripts.emission_memory_choices import without_graph_choices

    rows = [["bits"]] + [["gather"]] * 3
    options = dict(use_greedy=True, values_only=True, encoded_gather_depth=3, encoded_gather_in_place=True)
    changed = without_graph_choices(options)
    assert changed["encoded_gather_depth"] is None and not changed["encoded_gather_in_place"]
    _, report = search(rows, options, 3, tmp_path, 3)
    assert [entry["encoding"] for entry in report["encodings"]] == ["tree", "raw", "values"]
    assert all(entry["temporal_frame"] == ["proved", "proved"] for entry in report["encodings"][1:])
    assert report["best_cycles"] <= report["seed_cycles"]
