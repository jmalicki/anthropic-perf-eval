"""Exercise the normal native record refine entry on a stored-child lease."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel_build_args import build_kernel_with_args
from scripts import emission_record_choices as adapter
from solver.count_bounds.stored_child_records import prepare, verify
from solver.emission_plan import expand_plan


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = deepcopy(plan["build_options"])
    options.update(
        forest_height=10,
        batch_size=256,
        rounds=16,
        memory_contract="graded",
        use_git_sha=False,
        address_forms={f"r3.g{g}": form for g, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    _, parent_consumer, target = options["packet_records"]
    parent_consumer["anchor"] = {"field": 3, "target_depth": 7, "chain_setup_offsets": True}
    target.update(offset=0, lease_values=False, tree_resident=119, lookup="anchor")
    options["packet_address_reuse_prefix"][7] = 0
    rows = expand_plan(plan, 16, 32, 10)
    directory = tmp_path_factory.mktemp("stored-child-provider")

    def build(name, opts):
        path = directory / f"{name}.json"
        tape, stats = build_kernel_with_args(**opts, emission_plan=rows, output_json=str(path), verbose=False)
        assert not stats.get("budget_exceeded")
        return path, tape, json.loads(path.read_bytes())

    source_path, original_tape, source = build("source", options)
    ctx = SimpleNamespace(forest_height=10, n_groups=32, rounds=16)
    original_record = adapter.verify(source_path, source, options["packet_records"], original_tape, ctx, options)
    assert original_record["ok"]
    assert all(sample["effects"]["tree"]["written"] == 384 for sample in original_record["samples"])
    _, recipes, scope = adapter.discover(source, rows=rows, options=options)
    new, records = adapter.candidate(("relative/stored-child",), recipes, source, options)
    path, tape, replacement = build("replacement", new)
    return options, source, recipes, scope, new, records, path, tape, replacement


def test_native_refine_keeps_original_and_verified_anchored_recipe(native):
    options, source, recipes, scope, new, records, path, tape, replacement = native
    assert set(recipes) == {"existing", "relative/stored-child"}
    assert adapter.candidate(("existing",), recipes, source, options)[0] == options
    assert new["address_forms"] == options["address_forms"]
    assert records[2] == options["packet_records"][2]
    assert scope == {"owned_store_packs": 19, "replacement_store_packs": 20, "gather_cursors": 192, "tree_origin": 119}
    ctx = SimpleNamespace(forest_height=10, n_groups=32, rounds=16)
    receipt = adapter.verify(path, source, records, tape, ctx, new)
    assert len(receipt["samples"]) == 4
    assert all(
        tuple(sample["effects"][key]["written"] for key in ("header", "tree", "indices", "values", "extra_room"))
        == (0, 384, 160, 256, 0)
        for sample in receipt["samples"]
    )
    assert replacement["run_options"]["memory_contract"] == source["run_options"]["memory_contract"]


def test_refuses_wrong_declared_tree_origin(native, monkeypatch):
    options, source, *_ = native
    lied = deepcopy(options)
    lied["packet_records"][2]["tree_resident"] += 8
    monkeypatch.setitem(source["run_options"], "packet_records", lied["packet_records"])
    with pytest.raises(ValueError, match="writer frame"):
        prepare(source, lied)


def test_rejects_observer_of_parent_padding(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    load = next(
        op for op in candidate["ssa_ops"] if op["opcode"] == "vload" and (op.get("region") or {}).get("depth") == 3
    )
    padding = candidate["vector_group_lanes"][load["dest"][1:-2]][3]
    observer = load | {
        "id": max(op["id"] for op in candidate["ssa_ops"]) + 1,
        "opcode": "debug",
        "engine": "debug",
        "dest": None,
        "region": {},
        "srcs": [{"VReg": {"id": padding, "width": "scalar"}}],
    }
    monkeypatch.setitem(candidate, "ssa_ops", [*candidate["ssa_ops"], observer])
    with pytest.raises(ValueError, match="different fields"):
        verify(source, candidate, options["packet_records"], records, facts)


def test_rejects_rebound_outgoing_tree_bit(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    bit = next(
        op
        for op in candidate["ssa_ops"]
        if op["opcode"] == "&"
        and (region := op.get("region") or {}).get("kind") == "index_step"
        and region.get("round") == 8
        and region.get("group") == 0
    )
    different = next(
        op
        for op in candidate["ssa_ops"]
        if op["opcode"] == "&"
        and (region := op.get("region") or {}).get("kind") == "index_step"
        and region.get("round") == 8
        and region.get("group") == 1
    )
    monkeypatch.setitem(bit, "srcs", [different["srcs"][0], bit["srcs"][1]])
    with pytest.raises(ValueError, match="outgoing carry lost its path operand"):
        verify(source, candidate, options["packet_records"], records, facts)
