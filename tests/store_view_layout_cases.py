"""Physical reallocation only shortens scratch liveness for proved store views."""

from copy import deepcopy

import pytest

from scripts.research.scratch_version_layout import ScratchLayout, allocate
from scripts.research.scratch_window_release import required_edges
from scripts.research.store_view_proof import StoreViewProof
from scripts.research.stored_d9_reallocate import checked_store_view_graph, materialize

SIZE = 32


def emitted():
    """The wide write commits two packet fields. A later wide write repairs the tail."""
    specs = [
        [("load", ["const", 0, 8], "v0_s", [8]), ("load", ["const", 1, 40], "v1_s", [40])],
        [("load", ["vload", 8, 0], "v2_v", ["v0_s"]), ("load", ["const", 2, 42], "v3_s", [42])],
        [("load", ["const", 3, 16], "v4_s", [16])],
        [("load", ["vload", 16, 3], "v5_v", ["v4_s"])],
        [("store", ["vstore", 1, 10], None, ["v1_s", "v2_v"])],
        [("store", ["vstore", 2, 16], None, ["v3_s", "v5_v"])],
        [("load", ["load", 25, 2], "v6_s", ["v3_s"])],
    ]

    def operand(value):
        if type(value) is int:
            return {"Imm": value}
        ident, width = value[1:].split("_")
        return {"VReg": {"id": int(ident), "width": "scalar" if width == "s" else "vector"}}

    meta = {"forest_height": 3, "batch_size": 16, "rounds": 1}
    code, ssa, physical = [], [], []
    for tick, bundle in enumerate(specs):
        issued = {}
        code.append(issued)
        for engine, slot, dest, srcs in bundle:
            issued.setdefault(engine, []).append(slot)
            ident = len(ssa)
            common = {"id": ident, "cycle": tick, "opcode": slot[0], "engine": engine}
            op = {**common, "dest": dest, "srcs": list(map(operand, srcs))}
            if tick == 4:
                op["vstore_view"] = 2
            ssa.append(op)
            physical.append({**common, "slot": [slot[0], *map(str, slot[1:])]})
    kernel = {**meta, "values_only": True, "instrs": code}
    schedule = {
        "run_options": {**meta, "scratch_size": SIZE},
        "ssa_ops": ssa,
        "ops": physical,
        "vector_group_lanes": {},
    }
    return kernel, schedule


def test_checked_view_recolors_with_full_write_and_no_padding_dependency():
    kernel, schedule = emitted()
    graph, proof = checked_store_view_graph(kernel, schedule, scratch_size=SIZE)
    assert proof.views == ((4, 0),)
    layout = ScratchLayout(kernel["instrs"], SIZE, demanded_vstores=proof.views)
    view = next(iter(layout.demanded_store_indices))
    assert graph.ops[view].reads == [1, 10, 11]
    repair = next(op for op in graph.ops if op.slot == ["vload", 16, 3])
    assert required_edges(graph, layout)[repair.index, view] == 0
    wide = ScratchLayout(kernel["instrs"], SIZE)
    wide_graph, _ = checked_store_view_graph(kernel, schedule, scratch_size=SIZE, keep_padding_live=True)
    assert required_edges(wide_graph, wide)[repair.index, view] == 1
    clocks = [op.cycle for op in graph.ops]
    # The first wide STORE can now coissue with the LOAD that overwrites
    # two unused source scratch words. Its own useful pair stays unchanged.
    clocks[view] = clocks[repair.index]
    with pytest.raises(ValueError, match="validated SSA proof"):
        materialize(graph, layout, clocks)
    result, report = materialize(graph, layout, clocks, store_views=proof)
    assert result[3]["store"][0][0] == "vstore"
    assert report["checked_word_reads"] == sum(len(op.reads) for op in graph.ops)

    bases = allocate(layout, SIZE)
    base_version = next(version for field, version, _ in layout.slots[view][3] if field == 2)
    # Even when both useful values fit, the regular hardware STORE reads eight words.
    bases[layout.root(base_version)] = SIZE - 2 - layout.offsets[base_version]
    with pytest.raises(ValueError, match="full physical width"):
        layout.lower(bases)


def test_checked_view_rejects_an_observed_tail_invalid_binding_and_changed_memory_order():
    kernel, schedule = emitted()
    graph, proof = checked_store_view_graph(kernel, schedule, scratch_size=SIZE)
    layout = ScratchLayout(kernel["instrs"], SIZE, demanded_vstores=proof.views)
    clocks = [op.cycle for op in graph.ops]
    stores = [op.index for op in graph.ops if op.engine == "store"]
    clocks[stores[1]] = clocks[stores[0]]
    with pytest.raises(ValueError, match="alternate clock violates"):
        materialize(graph, layout, clocks, store_views=proof)

    bad = deepcopy(schedule)
    bad["ops"].append(deepcopy(bad["ops"][6]))
    with pytest.raises(ValueError, match="duplicate"):
        StoreViewProof.validate(kernel, bad, scratch_size=SIZE)

    wrong_source = deepcopy(kernel)
    bad = deepcopy(schedule)
    wrong_source["instrs"][4]["store"][0][2] += 1
    bad["ops"][6]["slot"][2] = "11"
    with pytest.raises(ValueError, match="wrong-store"):
        StoreViewProof.validate(wrong_source, bad, scratch_size=SIZE)

    bad = deepcopy(schedule)
    bad["ssa_ops"][6]["vstore_view"] = 7
    with pytest.raises(ValueError, match="invalid-store-padding"):
        StoreViewProof.validate(kernel, bad, scratch_size=SIZE)

    bad_kernel = deepcopy(kernel)
    bad = deepcopy(schedule)
    # Reads at tick 5 see the wide-store tail, before the repair commits.
    bad_kernel["instrs"][5]["load"] = bad_kernel["instrs"][6].pop("load")
    bad["ops"][-1]["cycle"] = bad["ssa_ops"][-1]["cycle"] = 5
    with pytest.raises(ValueError, match="view-padding"):
        StoreViewProof.validate(bad_kernel, bad, scratch_size=SIZE)
