from dataclasses import replace

import pytest

from scripts.kernel_lift import CAP, Graph, KOp, check_schedule
from scripts.research.window_escape import verify_window_escape


def example():
    # Two anchor events have a two-tick lag and are pinned at 0 and 2.
    # Tick 1 has all but one ALU port committed. The two remaining ALUs
    # each require all three LOADs, even when one has to escape to tick 0.
    pinned = range(2, 2 + CAP["alu"] - 1)
    escapes = [pinned.stop, pinned.stop + 1]
    loads = list(range(escapes[-1] + 1, escapes[-1] + 4))
    engines = ["flow", "flow", *(["alu"] * (CAP["alu"] + 1)), *(["load"] * 3)]
    ops = [KOp(i, 0, engine, (), (), ()) for i, engine in enumerate(engines)]
    edges = {(0, 1): 2}
    for i in pinned:
        edges[0, i] = edges[i, 1] = 1
    for i in escapes:
        edges[i, 1] = 1
        for load in loads:
            edges[load, i] = 0
    proof = {
        "horizon": 3,
        "tight_window": ["alu", 1, 1],
        "escape_issues": escapes,
        "prefix": ["load", 0],
        "common_predecessors": loads,
    }
    return Graph(ops, edges, 0, set(), {}), proof


def test_cross_engine_window_escape():
    graph, proof = example()
    result = verify_window_escape(graph, proof)
    assert result["proved_bound"] == 4
    assert result["tight_window_issues"] + 1 == result["tight_window_capacity"]
    assert result["prefix_issues"] == 3
    assert result["prefix_capacity"] == 2
    four_ticks = [0, 3, *([1] * (CAP["alu"] - 1)), 1, 2, 0, 0, 1]
    assert check_schedule(graph, four_ticks) == []


def test_cross_engine_window_requires_each_escape_to_depend_on_charge():
    graph, proof = example()
    removed = proof["common_predecessors"][0], proof["escape_issues"][0]
    edges = {key: value for key, value in graph.edges.items() if key != removed}
    relaxed = replace(graph, edges=edges)
    with pytest.raises(ValueError, match="by every escape"):
        verify_window_escape(relaxed, proof)
    three_ticks = [0, 2, *([1] * (CAP["alu"] - 1)), 0, 1, 1, 0, 0]
    assert check_schedule(relaxed, three_ticks) == []


def test_cross_engine_window_rejects_aliasing_operation_ids():
    graph, proof = example()
    for bad in ([-1, *proof["common_predecessors"][1:]], [proof["common_predecessors"][0]] * 3):
        with pytest.raises(ValueError, match="distinct operation IDs"):
            verify_window_escape(graph, proof | {"common_predecessors": bad})


def test_cross_engine_window_rejects_additional_slack():
    graph, proof = example()
    edges = {key: value for key, value in graph.edges.items() if key != (0, 2)}
    with pytest.raises(ValueError, match="no issue is compelled"):
        verify_window_escape(replace(graph, edges=edges), proof)
