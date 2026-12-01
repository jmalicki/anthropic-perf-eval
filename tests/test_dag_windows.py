import itertools
import json
from copy import deepcopy
from pathlib import Path

import pytest

from solver.dag_windows.model import Graph
from solver.dag_windows.prove import prove
from solver.dag_windows.verify import verify


EXAMPLE = Path(__file__).resolve().parents[1] / "docs/research/dag-windows"


def read(name):
    return json.loads((EXAMPLE / f"{name}.json").read_text())


def enumerate_reduction(data):
    # Enumerate reachable executed subsets. All reduction edges have unit
    # latency, so a completed-node bit mask is the full state between ticks.
    caps = data["capacities"]
    nodes = data["nodes"]
    states = {frozenset()}
    for cycles in range(1, len(nodes) + 1):
        after = set()
        for done in states:
            ready = [n for n in nodes if n not in done and
                     all(p in done for p, dst, _ in data["edges"] if dst == n)]
            for size in range(1, len(ready) + 1):
                for bundle in itertools.combinations(ready, size):
                    if all(sum(nodes[n].get(r, 0) for n in bundle) <= cap for r, cap in caps.items()):
                        after.add(done.union(bundle))
        if frozenset(nodes) in after:
            return cycles
        states = after
    raise AssertionError("no schedule")


def test_reduction_certificate_and_independent_optimum():
    data = read("reduction")
    graph = Graph(data)
    saved = read("reduction-certificate")
    result = verify(graph, saved)
    assert result["status"] == "INFEASIBLE"
    assert verify(graph, saved, horizon=5)["status"] == "FEASIBLE"
    assert result["witness_makespan"] == result["floor_for_disjoint_horizons"] == enumerate_reduction(data) == 5
    for witness, expected in [(None, "UNKNOWN"), (read("reduction-witness"), "FEASIBLE")]:
        assert verify(graph, prove(graph, "fp", 5, 2, 2, witness))["status"] == expected
    overlap = prove(graph, "fp", 3, 2, 2)["result"]
    assert overlap["status"] == "UNKNOWN"
    assert overlap["floor_for_disjoint_horizons"] is None


def test_bad_claim_graph_price_or_witness_is_rejected():
    data = read("reduction")
    cert = read("reduction-certificate")
    for mutate in [lambda c: c["result"].update(status="FEASIBLE"),
                   lambda c: c["prices"]["head"].append(["capacity", "fp", 0, -1]),
                   lambda c: c["prices"]["head"].append(["edge", "a", "sum", 1, 1]),
                   lambda c: c["witness"].update(write=0)]:
        broken = deepcopy(cert)
        mutate(broken)
        with pytest.raises(ValueError):
            verify(Graph(data), broken)
    data["capacities"]["dma"] += 1
    with pytest.raises(ValueError, match="digest"):
        verify(Graph(data), cert)
    data["choices"] = {"sum": ["removed", "present"]}
    with pytest.raises(ValueError, match="fields"):
        Graph(data)


def test_lag_zero_lag_three_and_multiple_resources():
    graph = Graph({"schema": "mandatory-unit-dag/1", "scope": "fused forwarding",
                   "capacities": {"unit": 2, "port": 1},
                   "nodes": {"a": {"unit": 1}, "b": {"unit": 1, "port": 1}, "c": {"port": 1}},
                   "edges": [["a", "b", 0], ["b", "c", 3]]})
    witness = {"a": 0, "b": 0, "c": 3}
    assert graph.witness_length(witness) == 4
    assert verify(graph, prove(graph, "port", 4, 2, 1, witness))["status"] == "FEASIBLE"
    with pytest.raises(ValueError, match="precedence"):
        graph.witness_length({**witness, "c": 2})
