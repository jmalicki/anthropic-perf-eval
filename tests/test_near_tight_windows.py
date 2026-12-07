from dataclasses import replace

import pytest

from scripts.kernel_lift import Graph, KOp, check_schedule
from scripts.research.near_tight_windows import find_near_tight_proof, verify_near_tight_proof


def example():
    engines = ["store", "store", *(["valu"] * 7), "flow", "flow"]
    ops = [KOp(i, 0, engine, (), (), ()) for i, engine in enumerate(engines)]
    # Four VALUs fill tick 1, leaving room for only two of the three
    # candidates. Two candidates tie, but still count as two physical slots.
    edges = {(0, 1): 2, (0, 10): 2, (6, 7): 0, (7, 6): 0}
    for i in range(2, 6):
        edges[0, i] = edges[i, 1] = 1
    for i in range(6, 9):
        edges[0, i] = 1
        edges[i, 9] = 0
    proof = {
        "horizon": 3,
        "rounds": [[{"window": ["valu", 1, 1], "side": "right", "op": 9, "escapes": [6, 7, 8]}]],
        "overload": ["flow", 2, 2, [9, 10]],
    }
    return Graph(ops, edges, 0, set(), {}), proof


def test_spare_two_with_coissued_candidates():
    graph, proof = example()
    result = verify_near_tight_proof(graph, proof)
    assert result == {
        "bound": 4,
        "engine": "flow",
        "first_tick": 2,
        "last_tick": 2,
        "required_issues": 2,
        "available_slots": 1,
    }
    proof["rounds"][0][0]["escapes"].pop()
    with pytest.raises(ValueError, match="spare slots"):
        verify_near_tight_proof(graph, proof)
    assert verify_near_tight_proof(graph, find_near_tight_proof(graph, 3))["bound"] == 4
    assert find_near_tight_proof(graph, 4) is None
    assert check_schedule(graph, [0, 2, 1, 1, 1, 1, 1, 1, 2, 2, 3]) == []


def test_reverse_window_forces_a_common_predecessor():
    graph, proof = example()
    graph = replace(graph, edges={(j, i): lag for (i, j), lag in graph.edges.items()})
    proof["rounds"][0][0]["side"] = "left"
    proof["overload"][1:3] = [0, 0]
    result = verify_near_tight_proof(graph, proof)
    assert result["bound"] == 4
    assert verify_near_tight_proof(graph, find_near_tight_proof(graph, 3))["bound"] == 4


def test_missing_dependency_has_a_three_tick_schedule():
    graph, proof = example()
    edges = dict(graph.edges)
    del edges[8, 9]
    control = replace(graph, edges=edges)
    with pytest.raises(ValueError, match="lacks a path"):
        verify_near_tight_proof(control, proof)
    assert find_near_tight_proof(control, 3) is None
    assert check_schedule(control, [0, 2, 1, 1, 1, 1, 1, 1, 2, 1, 2]) == []


def test_excluded_and_duplicate_issues_are_refused():
    graph, proof = example()
    with pytest.raises(ValueError, match="mandatory one-sided"):
        verify_near_tight_proof(graph, proof, excluded={8})
    assert find_near_tight_proof(graph, 3, excluded={8}) is None
    proof["rounds"][0][0]["escapes"] = [6, 7, 7]
    with pytest.raises(ValueError, match="distinct operation IDs"):
        verify_near_tight_proof(graph, proof)
