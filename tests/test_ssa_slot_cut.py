from scripts.research.ssa_slot_cut import IssuedGraph, backward_cut, work


def test_cut_stops_at_outputs_and_owns_shared_setup_once():
    parents = {
        "fixed output": {"cut port", "shared"},
        "cut port": {"inside a", "inside b", "shared"},
        "inside a": {"cut setup"},
        "inside b": {"cut setup"},
        "cut setup": set(),
        "shared": set(),
        "dead": {"shared"},
    }
    cut = backward_cut(parents, {"fixed output"}, {"cut port"})
    assert cut.retained == {"fixed output", "shared"}
    assert cut.replacement == {"cut port", "inside a", "inside b", "cut setup"}
    assert cut.unused == {"dead"}
    assert cut.imports == {("shared", "cut port")}
    assert cut.exports == {("cut port", "fixed output")}


def test_issued_graph_reads_prebundle_scratch_and_tracks_memory_version():
    bundles = [
        {"load": [["const", 1, 0], ["const", 2, 3]]},
        {"alu": [["+", 1, 2, 2]], "flow": [["add_imm", 3, 1, 7]]},
        {"store": [["store", 1, 3]]},
        {"load": [["load", 4, 1]]},
    ]
    lowered = [
        {"id": i, "cycle": tick, "engine": engine, "opcode": slot[0], "slot": slot}
        for i, (tick, engine, slot) in enumerate(
            (tick, engine, slot)
            for tick, bundle in enumerate(bundles)
            for engine, slots in bundle.items()
            for slot in slots
        )
    ]
    ssa = [{"id": row["id"], "engine": row["engine"], "opcode": row["opcode"]} for row in lowered]
    ssa[-1]["mem_deps"] = [{"kind": "raw", "source": 4}]
    kernel = {"instrs": bundles}
    graph = IssuedGraph(kernel, {"ssa_ops": ssa, "ops": list(reversed(lowered))})
    assert graph.parents[1, "flow", 0] == {(0, "load", 0)}
    assert graph.parents[3, "load", 0] == {(1, "alu", 0), (2, "store", 0)}
    cut = backward_cut(graph.parents, {(3, "load", 0)}, {(2, "store", 0)})
    assert cut.exports == {((2, "store", 0), (3, "load", 0))}
    assert work(cut.replacement) == {"alu": 0, "valu": 0, "load": 1, "store": 1, "flow": 1, "arith": 0}
    assert graph.reconstruct(kernel, cut) == kernel


def test_raw_setup_window_cover_uses_unaligned_windows_when_they_help():
    from scripts.research.compare_d5_setup_loads import cover_starts

    assert cover_starts({2, 3, 9, 11, 17, 18, 19}, 8) == [2, 11, 19]
    assert cover_starts(set(), 8) == []
