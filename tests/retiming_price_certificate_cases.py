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


def test_synchronous_issue_projection_matches_explicit_engine_assignments():
    from collections import Counter

    from scripts.research.retiming_price_certificate import issue_resources

    for scalar, mandatory, eligible in product(range(16), range(9), range(10)):
        issues = [("alu", ["+", 0, 1, 2])] * scalar + [("valu", ["multiply_add", 0, 8, 16, 24])] * mandatory
        issues.extend([("valu", ["^", 0, 8, 16])] * eligible)
        demand, capacities = issue_resources(issues, {"alu": 12, "valu": 6}, True)
        used = Counter()
        for job in demand:
            used.update(job)
        pooled = all(used[name] <= cap for name, cap in capacities.items())
        assert pooled == any(scalar + 8 * n <= 12 and mandatory + eligible - n <= 6 for n in range(eligible + 1))


def test_certificate_binds_opcode_bearing_graph_to_its_encoding():
    from dataclasses import replace

    # All seven vector instructions are simultaneous. The seventh can use eight
    # scalar slots. Under fixed encodings the VALU price alone rules this out.
    ops = [{"engine": "valu", "slot": ["vbroadcast", 8 * i, 96], "cycle": 0} for i in range(6)]
    ops.append({"engine": "valu", "slot": ["^", 48, 56, 64], "cycle": 0})
    data = {"ops": ops, "edges": []}
    fixed = Graph.from_json(data)
    projected = Graph.from_json(data, project_valu_shift=True)
    fixed_cert = Certificate(1, 0, 0, (Price("valu", 0, 1),))
    flex_cert = replace(fixed_cert, project_valu_shift=True)
    assert verify(fixed, fixed_cert).minimum_priced_work == 7
    assert verify(projected, flex_cert).status == "inconclusive"
    assert verify(projected, flex_cert).minimum_priced_work == 6
    with pytest.raises(ValueError, match="agree"):
        verify(fixed, flex_cert)
    with pytest.raises(ValueError, match="opcode"):
        Graph.from_json({"ops": [{"engine": "valu", "cycle": 0}], "edges": []}, project_valu_shift=True)
    with pytest.raises(ValueError, match="original tape"):
        Graph.from_json({"cycle": [0], "cost": [{"valu": 1}], "preds": [[]]}, project_valu_shift=True)
    with pytest.raises(ValueError, match="boolean"):
        Certificate.from_json({"horizon": 1, "earlier": 0, "later": 0, "prices": [], "project_valu_shift": "false"})


@pytest.mark.parametrize(
    ("engine", "slot", "message"),
    [
        ("valu", ["unknown", 0, 8, 16], "unsupported instruction"),
        ("valu", ["/", 0, 8, 16], "unsupported instruction"),
        ("flow", ["jump", 0], "unsupported straight-line FLOW instruction"),
        ("alu", ["+", 0, "1", 2], "non-integer instruction operand"),
        ("alu", ["+", 0, [1], 2], "non-integer instruction operand"),
        ("valu", ["^", 0, 8], "unsupported instruction"),
        ("valu", ["multiply_add", 0, 8, 16], "unsupported instruction"),
        ("store", ["vstore", 0, 1535], "invalid scratch operand"),
    ],
)
def test_shift_mode_rejects_invalid_physical_graph_slots(engine, slot, message):
    graph = {"ops": [{"engine": engine, "slot": slot, "cycle": 0}], "edges": []}
    with pytest.raises(ValueError, match=message):
        Graph.from_json(graph, project_valu_shift=True)


def test_conditional_price_cutoffs_match_exhaustive_small_graphs():
    from scripts.research.retiming_price_certificate import price_curves, threshold_costs
    from scripts.research.retiming_price_propagation import propagate

    cycles = [0, 1, 1, 2]
    demand = [{"a": 1}, {"b": 2}, {"a": 2, "b": 1}, {"b": 1}]
    certs = (
        Certificate(3, 2, 2, (Price("a", 0, 1, 3), Price("b", 2, 3, 2), Price("a", 0, 2))),
        Certificate(3, 2, 2, (Price("a", 1, 3, 2), Price("b", 0, 2))),
        Certificate(3, 2, 2, (Price("a", 0, 1), Price("b", 1, 2))),
    )
    for bits in product([False, True], repeat=4):
        possible = ((0, 1, 0), (1, 0, 0), (0, 2, 1), (2, 3, 0))
        preds = [[] for _ in cycles]
        for active, (i, j, lag) in zip(bits, possible, strict=True):
            if active:
                preds[j].append((i, lag))
        graph = Graph(cycles, demand, preds, {"a": 2, "b": 1}, [None, (0, 2), (0, 2), (1, 2)])
        for cert in certs:
            checked = propagate(graph, cert, 100)
            original = verify(graph, cert)
            assert checked.result.minimum_priced_work == original.minimum_priced_work
            assert checked.result.status == original.status
            limited = propagate(graph, cert, 1)
            assert limited.result.minimum_priced_work == original.minimum_priced_work
            assert limited.cutoff_tests <= 1
            assert set(limited.proved_cutoffs) <= set(checked.proved_cutoffs)
            groups, low, high, grouped = collapse(graph, cert)
            supply, curves = price_curves(graph.capacities, cert)
            _, coeff = threshold_costs(low, high, grouped, curves)
            feasible = [
                schedule
                for schedule in product(*(range(a, b + 1) for a, b in zip(low, high, strict=True)))
                if all(schedule[dst] >= schedule[src] + lag for dst, row in enumerate(groups.preds) for src, lag in row)
                and sum(
                    grouped[job].get(price.resource, 0) * price.weight
                    for job, tick in enumerate(schedule)
                    for price in cert.prices
                    if price.start <= tick < price.stop
                )
                <= supply
            ]
            actual = {(cut.operations, cut.tick, cut.at_or_before) for cut in checked.proved_cutoffs}
            if not feasible:
                assert not actual
                continue
            expected = {
                (tuple(groups.members[job]), tick, side)
                for job, tick in coeff
                for side in (False, True)
                if all((schedule[job] <= tick) == side for schedule in feasible)
            }
            assert actual == expected
            assert checked.cutoff_tests == len(coeff)
            for cut in checked.proved_cutoffs:
                assert cut.opposing_priced_work > supply


def test_shift_mode_accepts_physical_division_spellings():
    ops = [{"engine": "valu", "slot": [opcode, 0, 8, 16], "cycle": 0} for opcode in ("//", "cdiv")]
    graph = Graph.from_json({"ops": ops, "edges": []}, project_valu_shift=True)
    assert graph.demand == [{"arithmetic lanes": 8}] * 2


def test_shift_mode_rejects_relaxed_scratch_tape():
    with pytest.raises(ValueError, match="machine-legal"):
        Graph.from_json({"instrs": [], "relaxed_scratch": True}, project_valu_shift=True)


def test_independent_lane_clocks_keep_lane_dependencies_and_memory_order():
    tape = {
        "instrs": [
            {"load": [["const", 24, 2], ["const", 25, 3]]},
            {"valu": [["+", 0, 24, 32]]},
            {"alu": [["^", 48, 0, 1]], "store": [["store", 40, 2]]},
            {"load": [["load", 50, 40]], "alu": [["+", 0, 48, 3]]},
            {"valu": [["vbroadcast", 56, 50]]},
        ]
    }
    g = Graph.from_tape(tape, project_valu_shift=True, independent_lanes=True)
    lanes = [j for j, d in enumerate(g.demand) if d == {"arithmetic lanes": 1}]
    assert len(lanes) == 8
    assert g.predecessors[lanes[0]] == [(0, 1)]
    assert g.predecessors[lanes[1]] == [(1, 1)]
    assert not g.predecessors[lanes[2]]
    consumer = next(j for j, t in enumerate(g.cycles) if t == 2 and "alu" in g.demand[j])
    store = next(j for j, d in enumerate(g.demand) if "store" in d)
    load = next(j for j, t in enumerate(g.cycles) if t == 3 and "load" in g.demand[j])
    assert set(g.predecessors[consumer]) == {(lanes[0], 1), (lanes[1], 1)}
    assert (lanes[2], 1) in g.predecessors[store]
    assert (store, 1) in g.predecessors[load]
    assert g.demand[-1] == {"valu": 1, "arithmetic lanes": 8}
    assert (load, 1) in g.predecessors[-1]

    overwrite = next(j for j, t in enumerate(g.cycles) if t == 3 and "alu" in g.demand[j])
    assert (lanes[0], 1) in g.predecessors[overwrite]
    for scope in ("renamed", "scratch-dataflow"):
        relaxed = Graph.from_tape(tape, project_valu_shift=True, independent_lanes=True, dependency_scope=scope)
        # Retain lane-specific RAWs and remove the original physical write order.
        assert set(relaxed.predecessors[consumer]) == {(lanes[0], 1), (lanes[1], 1)}
        assert (consumer, 1) in relaxed.predecessors[overwrite]
        assert (lanes[0], 1) not in relaxed.predecessors[overwrite]
        assert ((store, 1) in relaxed.predecessors[load]) == (scope == "renamed")


def test_independent_lane_price_can_be_strictly_lower_than_whole_issue_price():
    tape = {"instrs": [{"load": [["const", 31, 3]]}, {"valu": [["+", 0, 24, 32]]}]}
    price = Certificate(2, 1, 1, (Price("arithmetic lanes", 1, 2),), project_valu_shift=True)
    whole = Graph.from_tape(tape, project_valu_shift=True)
    split = Graph.from_tape(tape, project_valu_shift=True, independent_lanes=True)
    assert verify(whole, price).minimum_priced_work == 8
    assert verify(split, price).minimum_priced_work == 1


@pytest.mark.parametrize("split", [False, True])
def test_scratch_renaming_keeps_in_place_raw_and_can_release_memory_order(split):
    tape = {
        "instrs": [
            {"load": [["const", 8, 4]]},
            {"alu": [["+", 8, 8, 0]]},
            {"store": [["store", 0, 8]]},
            {"load": [["load", 16, 0]]},
            {"load": [["const", 8, 5]]},
        ]
    }
    for scope in ("physical", "renamed", "scratch-dataflow"):
        model = Graph.from_tape(tape, project_valu_shift=True, independent_lanes=split, dependency_scope=scope)
        assert (0, 1) in model.predecessors[1]
        assert (1, 1) in model.predecessors[2]
        assert ((2, 1) in model.predecessors[3]) == (scope != "scratch-dataflow")
        assert ((1, 1) in model.predecessors[4]) == (scope == "physical")
        assert ((2, 0) in model.predecessors[4]) == (scope == "physical")
