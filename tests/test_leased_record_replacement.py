import json
from pathlib import Path

import pytest

from kernel_build_args import build_kernel_with_args
from scripts import emission_record_choices as adapter
from solver.count_bounds.leased_records import derive, inventory, verify_payload, verify_replacement
from solver.count_bounds.record_region import place_relative_records
from solver.emission_plan import expand_plan


@pytest.fixture(scope="module")
def graphs(tmp_path_factory):
    p = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = p["build_options"] | {
        "forest_height": 10,
        "batch_size": 256,
        "enable_eliminate_vbroadcast": False,
        "use_git_sha": False,
        "address_forms": {f"r3.g{i}": v for i, v in enumerate(p["incumbent"]["address_encoding"])},
    }
    rows = expand_plan(p, 16, 32, 10)
    path = tmp_path_factory.mktemp("native-existing-lease") / "native.json"

    def build(opts):
        build_kernel_with_args(**opts, emission_plan=rows, output_json=str(path), verbose=False)
        return json.loads(path.read_bytes())

    source = build(options)
    records, updates, edges = derive(source, options)
    return options, source, build(options | updates | {"packet_records": records}), records, edges


def test_existing_lease_rebound_without_dropping_downstream_cursor(graphs):
    options, source, candidate, records, edges = graphs
    assert adapter.control(options) == options
    assert len(edges) == 192
    stores = verify_replacement(candidate, records, edges)
    assert sorted(stores["load_data"]) == list(range(0, 504, 8))
    verify_payload(source, candidate, options["packet_records"], place_relative_records(8, 3, 3, 256))


def test_wrong_writer_base_and_reordered_payload_rejected(graphs, monkeypatch):
    options, source, candidate, _, _ = graphs
    store = next(o for o in candidate["ssa_ops"] if o["opcode"] == "vstore")
    output = next(o for o in reversed(candidate["ssa_ops"]) if o["opcode"] == "vstore")
    with monkeypatch.context() as mp:
        mp.setitem(store, "srcs", [output["srcs"][0], store["srcs"][1]])
        with pytest.raises(ValueError, match="writer base"):
            inventory(candidate)
    word = str(store["srcs"][1]["VReg"]["id"])
    lanes = candidate["vector_group_lanes"][word]
    monkeypatch.setitem(candidate["vector_group_lanes"], word, [lanes[1], lanes[0], *lanes[2:]])
    with pytest.raises(ValueError, match="different symbolic tree field"):
        verify_payload(source, candidate, options["packet_records"], place_relative_records(8, 3, 3, 256))


def test_changed_cursor_has_no_unclassified_observer(graphs, monkeypatch):
    options, source, _, _, _ = graphs
    reads = [o for o in source["ssa_ops"] if o["opcode"] == "vload" and o.get("region", {}).get("depth") == 5]
    observer = reads[0] | {
        "id": max(o["id"] for o in source["ssa_ops"]) + 1,
        "dest": None,
        "opcode": "unhandled",
        "region": {},
    }
    monkeypatch.setitem(source, "ssa_ops", [*source["ssa_ops"], observer])
    with pytest.raises(ValueError, match="escapes"):
        derive(source, options)


def test_recovered_cursor_requires_original_group_index(graphs, monkeypatch):
    _, _, candidate, records, edges = graphs
    by_id = {op["id"]: op for op in candidate["ssa_ops"]}
    loads = [
        o
        for o in by_id.values()
        if o["opcode"] == "vload"
        and o.get("region", {}).get("depth") == records[2]["depth"]
        and o.get("region", {}).get("kind", "").startswith("tree_access:")
    ]
    first = by_id[loads[0]["dep_ids"][0]]
    other = by_id[next(o for o in loads if o["region"]["group"] != loads[0]["region"]["group"])["dep_ids"][0]]
    monkeypatch.setitem(first, "srcs", [other["srcs"][0], *first["srcs"][1:]])
    with pytest.raises(ValueError, match="mirrored ordinal"):
        verify_replacement(candidate, records, edges)


@pytest.mark.parametrize("throw", [False, True])
def test_scratch_failure_declines_optional_replacement(graphs, monkeypatch, throw):
    import kernel_build_args
    from scheduler_rs import ScratchBudgetExceeded
    from solver.count_bounds.leased_records import propose_existing

    options, source, _, _, _ = graphs

    def exhausted(**kwargs):
        if throw:
            raise ScratchBudgetExceeded("test budget")
        return [], {"budget_exceeded": True}

    monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", exhausted)
    with pytest.raises(ValueError, match="relative record candidate exceeds scratch"):
        propose_existing(source, options)
    assert adapter.control(options)["packet_records"] == options["packet_records"]
