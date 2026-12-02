"""Exercise the typed hash/node join and both physical backings on repeated visits."""

import json
from pathlib import Path

import pytest

from kernel_build_args import build_kernel_with_args, emission_options
from solver.count_bounds.replay import simulate
from verification.ssa_equivalence import check_temporal_equivalence


@pytest.mark.parametrize("in_place", [False, True])
def test_encoded_gather_repeated_visit_and_memory_frame(tmp_path, in_place):
    # A four-level tree visits depth three twice in eight rounds.
    options = dict(
        rounds=8,
        batch_size=16,
        forest_height=3,
        values_only=True,
        merge_hash_stages=True,
        use_greedy=True,
        emission_plan=[["bits", "bits"]] + [["gather", "gather"]] * 3 + [["bits", "bits"]] + [["gather", "gather"]] * 3,
    )
    raw_path = tmp_path / "raw.json"
    build_kernel_with_args(verbose=False, output_json=str(raw_path), **options)
    adjusted_path = tmp_path / "adjusted.json"
    instrs, _ = build_kernel_with_args(
        verbose=False,
        output_json=str(adjusted_path),
        encoded_gather_depth=3,
        encoded_gather_in_place=in_place,
        **options,
    )
    assert simulate(dict(instrs=instrs, rounds=8, batch_size=16, forest_height=3, values_only=True)) > 0
    results = check_temporal_equivalence(
        json.loads(raw_path.read_text()), json.loads(adjusted_path.read_text()), values_only=True, shape=(8, 16, 3)
    )
    assert all(result.ok for result in results)


def test_empty_or_undersized_backing_and_plan_precedence():
    plan = {"access": ["bits"], "encoded_gather_depth": 4, "encoded_gather_in_place": True}
    assert emission_options({"emission_plan": plan, "rounds": 1, "batch_size": 8}.get)["encoded_gather_in_place"]
    with pytest.raises(ValueError, match="encoded_gather_depth"):
        build_kernel_with_args(rounds=8, batch_size=8, forest_height=4, encoded_gather_depth=4)
    with pytest.raises(ValueError, match="encoded_gather_in_place"):
        build_kernel_with_args(rounds=4, batch_size=8, forest_height=4, encoded_gather_in_place=True)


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


def test_shared_preparation_and_pending_covers_use_native_sites_without_cycles(tmp_path):
    from scripts.encoded_gather_providers import discover, rank

    rows = ([["bits"]] + [["gather"]] * 3) * 2
    capture = tmp_path / "source.json"
    from scripts.emission_encoded_gather_choices import unplaced_graph

    graph = unplaced_graph(
        dict(forest_height=3, batch_size=8, rounds=8, use_greedy=True, values_only=True, emission_plan=rows), capture
    )
    problem, info = discover(graph, graph["raw_gather_consumers"], 3, 8, "raw")
    assert info["sites"] == [[3, 0], [7, 0]]
    assert info["constructor_vectors"] == 1
    values = next(p for p in problem.providers if p.id == "values")
    assert values.setup == ("prepare-values",)
    assert len(values.outputs) == 3  # two consumers and a protected tree
    assert rank(problem, "raw", 0)["pending"] == ["tree", "values"]


def test_packet_address_form_follows_semantic_site_on_another_gather_graph(tmp_path):
    from scripts.address_forms_producer import implements, match_sites, rematch_packet_addresses
    from solver.emission_plan import expand_plan

    path = Path(__file__).resolve().parents[1] / "docs/studies/stage1-portable-address-902-plan.json"
    plan = json.loads(path.read_text())
    rows = expand_plan(plan, 16, 32, 10)
    rows[3][-1] = "gather"
    # Split packet and ordinary consumers at the same depth so constructor
    # insertion moves the VRegs of matched packet addresses after it.
    reuse = list(plan["build_options"]["packet_address_reuse_prefix"])
    reuse[5] = 16
    options = dict(
        plan["build_options"],
        emission_plan=rows,
        shallow_packet_groups=[16, 32],
        packet_address_reuse_prefix=reuse,
        scratch_budget_override=8192,
        verbose=False,
    )

    from scripts.emission_encoded_gather_choices import unplaced_graph

    def emit(name, **extra):
        return unplaced_graph(dict(options, **extra), tmp_path / f"{name}.json")

    raw = emit("raw")
    site = match_sites(raw)[0]
    original, _, _ = rematch_packet_addresses(raw, {site["dest"]: "b"}, {})
    adjusted = dict(encoded_gather_depth=3, encoded_gather_in_place=True)
    new = emit("new", **adjusted)
    _, encoding, mapped = rematch_packet_addresses(new, None, original)
    # The mapped choice names the same site by (round, group), not the raw graph's VReg id.
    region = site["region"]
    assert mapped["address_forms"] == {f"r{region['round']}.g{region['group']}": "b"}
    capture = tmp_path / "lowered.json"
    build_kernel_with_args(**dict(options, **adjusted, **mapped), output_json=str(capture))
    checked = json.loads(capture.read_text())
    assert implements(checked, encoding, new)["checked"] == [f"site {addr}=b" for addr in encoding]


def test_encoded_value_backing_requires_disjoint_record_footprint():
    batch = 136
    options = dict(
        rounds=7,
        batch_size=batch,
        forest_height=6,
        values_only=True,
        use_greedy=True,
        index_form="mirrored",
        execution_contract="graded",
        emission_plan=[["bits"] * 17] + [["gather"] * 17] * 6,
        encoded_gather_depth=3,
    )
    record = {"depth": 4, "offset": batch, "fields": [0, 1, 2], "lease_values": True}
    with pytest.raises(ValueError, match="encoded gather values overlap"):
        build_kernel_with_args(**options, packet_records=[record], verbose=False)

    disjoint = record | {"offset": batch + 8}
    instrs, stats = build_kernel_with_args(**options, packet_records=[disjoint], verbose=False)
    assert not stats["budget_exceeded"]
    assert simulate(dict(instrs=instrs, rounds=7, batch_size=batch, forest_height=6, values_only=True)) > 0
