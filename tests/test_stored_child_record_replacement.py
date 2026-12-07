"""Exercise the normal native record refine entry on a stored-child lease."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel_build_args import build_kernel_with_args
from scripts import emission_record_choices as adapter
from solver.count_bounds.stored_child_records import NativeLease, prepare, verify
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


def test_rejects_load_offset_observing_repacked_index_words(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    inspected = NativeLease.read(candidate)
    vector = next(
        value for value in inspected.definitions if value[1] == "vector" and inspected.address(value) == (5, 92)
    )
    baseline_ops = candidate["ssa_ops"]
    observer = {
        "id": max(op["id"] for op in baseline_ops) + 1,
        "cycle": candidate["total_cycles"] - 1,
        "opcode": "load_offset",
        "engine": "load",
        "dest": f"v{candidate['vreg_count']}_v",
        "region": {},
        "dep_ids": [inspected.definitions[vector]["id"]],
        "srcs": [{"VReg": {"id": vector[0], "width": "vector"}}, {"Imm": 0}],
    }
    monkeypatch.setitem(candidate, "ssa_ops", [*baseline_ops, observer])
    with pytest.raises(ValueError, match="unclassified load-engine operation: load_offset"):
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


def test_rejects_unproved_absolute_index_read(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    baseline = candidate["ssa_ops"]
    next_id = max(op["id"] for op in baseline) + 1
    fresh = candidate["vreg_count"]
    absolute = 8 + (1 << (options["forest_height"] + 1)) - 1 + 152
    pointer = {
        "id": next_id,
        "opcode": "const",
        "engine": "load",
        "dest": f"v{fresh}_s",
        "srcs": [{"Imm": absolute}],
        "dep_ids": [],
    }
    reader = {
        "id": next_id + 1,
        "opcode": "load",
        "engine": "load",
        "dest": f"v{fresh + 1}_s",
        "srcs": [{"VReg": {"id": fresh, "width": "scalar"}}],
        "dep_ids": [next_id],
    }
    monkeypatch.setitem(candidate, "ssa_ops", [*baseline, pointer, reader])
    with pytest.raises(ValueError, match="outside the proved entry header window"):
        verify(source, candidate, options["packet_records"], records, facts)


def test_rejects_exchanged_raw_carry_multiplier_and_addend(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    raw_pack = NativeLease.read(candidate).pack((10, 10, 0))
    value, multiplier, addend = raw_pack["srcs"]
    monkeypatch.setitem(raw_pack, "srcs", [value, addend, multiplier])
    with pytest.raises(ValueError, match="outgoing Tree carry changed"):
        verify(source, candidate, options["packet_records"], records, facts)


@pytest.mark.parametrize("operand", ["lanes", "predicate"])
def test_rejects_misbound_demanded_packet_selector(native, monkeypatch, operand):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    predicates = {}
    for op in candidate["ssa_ops"]:
        info = op.get("region") or {}
        if op["opcode"] == "demanded_packet_select" and info.get("round") == 6 and op["srcs"][-1] == {"Imm": 0}:
            predicates[info["group"]] = op
    selector = predicates[0]
    inputs = list(selector["srcs"])
    if operand == "lanes":
        inputs[1], inputs[2] = inputs[2], inputs[1]
        expected = "does not preserve ordered parity lanes"
    else:
        inputs[0] = predicates[1]["srcs"][0]
        expected = "does not use the producing site's path bit"
    monkeypatch.setitem(selector, "srcs", inputs)
    with pytest.raises(ValueError, match=expected):
        verify(source, candidate, options["packet_records"], records, facts)


def test_rejects_exchanged_selector_result_lanes(native, monkeypatch):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    graph = NativeLease.read(candidate)
    select = next(
        op
        for op in candidate["ssa_ops"]
        if op["opcode"] == "demanded_packet_select"
        and (tag := op.get("region") or {}).get("round") == 6
        and tag.get("group") == 0
        and op["srcs"][-1] == {"Imm": 0}
    )
    lanes = graph.lanes[int(select["dest"][1:-2])]
    left, right = lanes[0], lanes[2]
    entries = [(left, right), (right, left)]
    for old, new in entries:
        (reader_id,) = graph.uses[old, "scalar"]
        reader = graph.ops[reader_id]
        prior = {"VReg": {"id": old, "width": "scalar"}}
        replacement = {"VReg": {"id": new, "width": "scalar"}}
        monkeypatch.setitem(reader, "srcs", [replacement if src == prior else src for src in reader["srcs"]])
    with pytest.raises(ValueError, match="packet XOR reader does not preserve the observed lane"):
        verify(source, candidate, options["packet_records"], records, facts)


@pytest.mark.parametrize(
    "base, load, wrap",
    [(5, "load", True), (4, "load", False), (4, "vload", False)],
    ids=("wrapped-index", "tree-to-index", "tree-vector-straddles-index"),
)
def test_rejects_fixed_reads_misclassified_by_region(native, monkeypatch, base, load, wrap):
    options, source, _, _, _, records, _, _, candidate = native
    _, _, facts = prepare(source, options)
    graph = NativeLease.read(candidate)
    base_reg, base_op = next(
        (reg, op) for reg, op in graph.definitions.items() if reg[1] == "scalar" and graph.address(reg) == (base, 0)
    )
    next_id = max(graph.ops) + 1
    fresh = candidate["vreg_count"]

    def register(id_):
        return {"VReg": {"id": id_, "width": "scalar"}}

    if wrap:
        # Index + (2**32 - 1) + 153 resolves to Index + 152 on either ABI.
        prefix = [
            {
                "id": next_id,
                "opcode": "const",
                "engine": "load",
                "dest": f"v{fresh}_s",
                "srcs": [{"Imm": 0xFFFFFFFF}],
                "dep_ids": [],
            },
            {
                "id": next_id + 1,
                "opcode": "+",
                "engine": "alu",
                "dest": f"v{fresh + 1}_s",
                "srcs": [register(base_reg[0]), register(fresh)],
                "dep_ids": [base_op["id"], next_id],
            },
        ]
        producer, start, offset = next_id + 1, fresh + 1, 153
        expected = "startup read observes the repacked index lease"
    else:
        prefix = []
        producer, start = base_op["id"], base_reg[0]
        tree_words = source["run_options"]["n_nodes"]
        offset = tree_words + 152 if load == "load" else tree_words - 4
        expected = "fixed read crosses the proved header-relative region"
    pointer = {
        "id": next_id + 2,
        "opcode": "add_imm",
        "engine": "flow",
        "dest": f"v{fresh + 2}_s",
        "srcs": [register(start), {"Imm": offset}],
        "dep_ids": [producer],
    }
    width = "v" if load == "vload" else "s"
    observer = {
        "id": next_id + 3,
        "opcode": load,
        "engine": "load",
        "dest": f"v{fresh + 3}_{width}",
        "srcs": [register(fresh + 2)],
        "dep_ids": [pointer["id"]],
    }
    monkeypatch.setitem(candidate, "ssa_ops", [*candidate["ssa_ops"], *prefix, pointer, observer])
    with pytest.raises(ValueError, match=expected):
        verify(source, candidate, options["packet_records"], records, facts)
