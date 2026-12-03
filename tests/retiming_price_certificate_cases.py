"""Run integer max-flow tests apart from the native scheduler extension."""

from itertools import combinations, product
import json
import sys

import pytest

from scripts.research.retiming_price_certificate import Certificate, Graph, Price, collapse, main, verify
from scripts.research.retiming_thresholds import projected_implications


def enumerate_cost(graph, cert):
    domains = []
    for i, tick in enumerate(graph.cycles):
        lo, hi = max(0, tick - cert.earlier), min(cert.horizon - 1, tick + cert.later)
        if graph.domains and graph.domains[i] is not None:
            a, b = graph.domains[i]
            lo, hi = max(lo, a), min(hi, b)
        domains.append(range(lo, hi + 1))
    candidates = []
    for schedule in product(*domains):
        if any(schedule[j] < schedule[i] + lag for j, row in enumerate(graph.predecessors) for i, lag in row):
            continue
        candidates.append(
            sum(
                graph.demand[j].get(price.resource, 0) * price.weight
                for j, tick in enumerate(schedule)
                for price in cert.prices
                if price.start <= tick < price.stop
            )
        )
    return min(candidates, default=None)


def test_sparse_price_projection_agrees_with_exhaustive_minimum():
    cycles = [0, 1, 1, 2]
    demand = [{"a": 1}, {"b": 2}, {"a": 2, "b": 1}, {"b": 1}]
    possible_edges = list(combinations(range(4), 2))
    certs = (
        Certificate(3, 2, 2, (Price("a", 0, 1, 3), Price("b", 2, 3, 2), Price("a", 0, 2))),
        Certificate(3, 1, 0, (Price("a", 1, 3), Price("b", 0, 2, 2), Price("b", 2, 3))),
        Certificate(3, 2, 2, (Price("a", 0, 1), Price("b", 1, 2))),
    )
    for bits in product([False, True], repeat=len(possible_edges)):
        preds = [[] for _ in cycles]
        for active, (i, j) in zip(bits, possible_edges, strict=True):
            if active:
                preds[j].append((i, (i + j) % 2))
        graph = Graph(cycles, demand, preds, {"a": 2, "b": 1}, [None, (0, 2), None, (2, 2)])
        for cert in certs:
            result = verify(graph, cert)
            assert result.minimum_priced_work == enumerate_cost(graph, cert)
            supply = sum(graph.capacities[p.resource] * p.weight * (p.stop - p.start) for p in cert.prices)
            assert result.priced_capacity == supply
            if result.minimum_priced_work is None:
                assert result.status == "precedence_infeasible"
            else:
                assert result.deficit == result.minimum_priced_work - supply
                assert (result.status == "capacity_infeasible") == (result.deficit > 0)


def mixed_graph(coissue=False):
    # a capacity alone can put job 0 at 1, and b alone can put job 1 at 0.
    # Precedence 0 <= 1 couples those choices. Jobs 2 and 3 are fixed.
    return Graph(
        [0, 1, 0, 1],
        [{"a": 1}, {"b": 1}, {"a": 1}, {"b": 1}],
        [[(1, 0)] if coissue else [], [(0, 0)], [], []],
        {"a": 1, "b": 1},
        [None, None, (0, 0), (1, 1)],
    )


@pytest.mark.parametrize("coissue", [False, True])
def test_mixed_price_obstruction_zero_lag_and_coissue(coissue):
    graph = mixed_graph(coissue)
    cert = Certificate(2, 1, 1, (Price("a", 0, 1), Price("b", 1, 2)))
    result = verify(graph, cert)
    assert (result.status, result.priced_capacity, result.minimum_priced_work, result.deficit) == (
        "capacity_infeasible",
        2,
        3,
        1,
    )
    assert result.coissue_groups == 4 - coissue
    assert result.minimum_priced_work == enumerate_cost(graph, cert)
    for price in cert.prices:
        assert verify(graph, Certificate(2, 1, 1, (price,))).status == "inconclusive"


def test_projected_relation_keeps_ancestor_and_same_job_implications():
    graph = Graph([0, 1, 2], [{}, {}, {}], [[], [(0, 1)], [(1, 0)]], {"a": 1})
    groups, lo, hi, _ = collapse(graph, Certificate(5, 2, 3, ()))
    first, second, third = groups.group
    key = (third, 2)
    # Tightest requirements: original job 1 <= 2 and original job 0 <= 1.
    interest = [(first, 0), (first, 1), (second, 2), key, (third, 3)]
    edges = set(projected_implications(groups, lo, hi, [key], interest))
    assert edges == {(key, (first, 1)), (key, (second, 2)), (key, (third, 3))}
    with pytest.raises(ValueError, match="must vary"):
        list(projected_implications(groups, lo, hi, [(second, 5)], [(first, 0)]))


def test_certificate_validation_and_cli(tmp_path, monkeypatch, capsys):
    graph = mixed_graph()
    with pytest.raises(ValueError, match="price weight"):
        verify(graph, Certificate(2, 1, 1, (Price("a", 0, 1, -1),)))
    with pytest.raises(ValueError, match="outside the horizon"):
        verify(graph, Certificate(2, 1, 1, (Price("a", 0, 3),)))
    with pytest.raises(ValueError, match="unknown predecessor"):
        Graph([0], [{}], [[(2, 0)]], {"a": 1})
    with pytest.raises(ValueError, match="positive latency"):
        verify(Graph([0, 0], [{}, {}], [[(1, 0)], [(0, 1)]], {"a": 1}), Certificate(2, 1, 1, ()))
    source, prices = tmp_path / "graph.json", tmp_path / "prices.json"
    source.write_text(
        json.dumps(
            {
                "cycle": graph.cycles,
                "cost": graph.demand,
                "preds": graph.predecessors,
                "bounds": graph.domains,
                "capacity": graph.capacities,
                "topo": [1, 0],
            }
        )
    )
    prices.write_text(
        json.dumps(
            {
                "horizon": 2,
                "earlier": 1,
                "later": 1,
                "prices": [{"resource": "a", "start": 0, "stop": 1}, {"resource": "b", "start": 1, "stop": 2}],
            }
        )
    )
    monkeypatch.setattr(sys, "argv", ["retiming_price_certificate", str(source), str(prices)])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["deficit"] == 1
