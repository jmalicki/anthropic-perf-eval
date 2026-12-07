"""Check inclusive-cut bucket repair against enumerated legal schedules."""

from bisect import bisect_left
from collections import Counter
from itertools import combinations, product

from ortools.sat.python import cp_model
import pytest

from scripts.research.retiming_buckets import (
    BucketModel,
    build_bucket_model,
    interval_ends,
    solve_buckets,
    use_counted_cutoffs,
)
from scripts.research.retiming_price_certificate import Graph


def assignments(model: BucketModel) -> set[tuple[int, ...]]:
    class Collector(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.assignments = set()

        def on_solution_callback(self):
            self.assignments.add(tuple(model.assignment(self)))

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.max_deterministic_time = 0.5
    collector = Collector()
    status = solver.solve(model.model, collector)
    assert status == (cp_model.OPTIMAL if collector.assignments else cp_model.INFEASIBLE)
    return collector.assignments


def exhaustive(
    graph: Graph, model: BucketModel, advance: int | None = None, delay: int | None = None
) -> set[tuple[int, ...]]:
    ranges = []
    for job, original in enumerate(graph.cycles):
        low, high = 0, model.ends[-1]
        if advance is not None:
            low = max(low, original - advance)
        if delay is not None:
            high = min(high, original + delay)
        if graph.domains is not None and (bounds := graph.domains[job]) is not None:
            bound_low, bound_high = bounds
            low, high = max(low, bound_low), min(high, bound_high)
        ranges.append(range(low, high + 1))

    result = set()
    for times in product(*ranges):
        if any(times[dest] < times[src] + lag for dest, preds in enumerate(graph.predecessors) for src, lag in preds):
            continue
        demand = Counter()
        for time, resources in zip(times, graph.demand, strict=True):
            for engine, amount in resources.items():
                demand[time, engine] += amount
        if any(amount > graph.capacities[engine] for (_, engine), amount in demand.items()):
            continue
        result.add(tuple(bisect_left(model.ends, times[group[0]]) for group in model.groups.members))
    return result


def test_endpoint_partition():
    assert interval_ends(10, 2, 2, 3) == [0, 1, 4, 7, 8, 9]
    assert interval_ends(3, 2, 2) == [0, 1, 2]
    assert interval_ends(10, 0, 0) == [9]
    assert interval_ends(10, 0, 0, 1) == list(range(10))
    with pytest.raises(ValueError, match="interior width"):
        interval_ends(10, 2, 2, 0)


def test_unit_buckets_match_exhaustive_four_op_dags():
    edges = list(combinations(range(4), 2))
    for selected in product((False, True), repeat=len(edges)):
        preds: list[list[tuple[int, int]]] = [[], [], [], []]
        for (src, dest), include in zip(edges, selected, strict=True):
            if include:
                preds[dest].append((src, (src + dest) % 2))
        graph = Graph(
            [0, 1, 1, 2],
            [{"valu": 1}, {"alu": 1}, {"alu": 1, "load": 1}, {"valu": 1, "flow": 1, "store": 1}],
            preds,
            dict.fromkeys(("alu", "valu", "load", "store", "flow"), 1),
            [None, (0, 2), (0, 2), None],
        )
        unit = build_bucket_model(graph, 4, range(4), advance=1, delay=1)
        coarse = build_bucket_model(graph, 4, [0, 2], advance=1, delay=1)
        assert assignments(unit) == exhaustive(graph, unit, 1, 1)
        assert exhaustive(graph, coarse, 1, 1) <= assignments(coarse)


def test_zero_lag_scc_preserves_same_tick_and_combined_issue_demand():
    graph = Graph([0, 0, 0], [{"alu": 1}] * 3, [[(1, 0)], [(0, 0)], [(1, 0)]], {"alu": 3})
    model = build_bucket_model(graph, 3, range(3))
    assert sorted(map(len, model.groups.members)) == [1, 2]
    actual = assignments(model)
    assert actual == exhaustive(graph, model)
    assert {(0, 0), (1, 1), (2, 2)} <= actual

    constrained = Graph(graph.cycles, graph.demand, graph.predecessors, {"alu": 2})
    model = build_bucket_model(constrained, 3, range(3))
    actual = assignments(model)
    assert actual == exhaustive(constrained, model)
    assert actual and all(first != second for first, second in actual)


def test_empty_domain_and_coarse_feasibility_without_a_legal_schedule():
    graph = Graph([0, 0], [{"alu": 1}] * 2, [[], []], {"alu": 1}, [(0, 0), (0, 0)])
    coarse = build_bucket_model(graph, 2, [])
    unit = build_bucket_model(graph, 2, range(2))
    assert not exhaustive(graph, coarse)
    assert assignments(coarse) == {(0, 0)}
    assert not assignments(unit)
    report = solve_buckets(coarse, 1.0, 10.0)
    assert report["verdict"] == "feasible_coarse_assignment"
    assert report["group_buckets"] == [0, 0]
    report = solve_buckets(unit, 1.0, 10.0)
    assert report["verdict"] == "infeasible_in_scoped_window"
    assert report["empty_domains"] == 0
    late = Graph([2], [{"load": 1}], [[]], {"load": 1})
    report = solve_buckets(build_bucket_model(late, 2, [], advance=0), 1.0, 10.0)
    assert report["verdict"] == "infeasible_in_scoped_window"
    assert report["empty_domains"] == 1
    report = solve_buckets(build_bucket_model(late, 2, []), 1.0, 10.0)
    assert report["verdict"] == "feasible_coarse_assignment"


def test_sparse_cutoff_arcs_preserve_full_reachability():
    from scripts.research.retiming_calendar import build_bucket_calendar
    from scripts.research.retiming_thresholds import projected_implications

    # Mixed lags and missing cutoffs force the projection to cross some
    # retained thresholds and stop at others. Check every cutoff partition.
    graph = Graph(
        [0, 1, 2, 3, 4],
        [{"alu": 1}] * 5,
        [[], [(0, 1)], [(0, 2)], [(1, 0), (2, 1)], [(1, 1), (3, 0)]],
        {"alu": 4},
    )
    omitted = 0
    for mask in range(1 << 6):
        ends = [t for t in range(6) if mask & (1 << t)]
        cal = build_bucket_calendar(graph, 7, ends)
        full = set(projected_implications(cal.groups, cal.lower, cal.upper, cal.thresholds, cal.thresholds))
        arcs = set(cal.implications())
        assert arcs <= full
        reached = {source: set() for source in cal.thresholds}
        for source, target in arcs:
            reached[source].add(target)
        for job in cal.groups.order:
            for t in reversed(cal.cuts_by_group[job]):
                downstream = reached[job, t]
                for target in tuple(downstream):
                    downstream.update(reached[target])
        assert {(source, target) for source, targets in reached.items() for target in targets} == full
        omitted += len(full) - len(arcs)
    assert omitted > 0


def test_unit_bucket_can_shift_one_of_seven_vectors_to_scalar_alus():
    ops = [{"engine": "valu", "slot": ["vbroadcast", 8 * j, 100], "cycle": 0} for j in range(6)]
    ops.append({"engine": "valu", "slot": ["^", 48, 56, 64], "cycle": 1})
    data = {"ops": ops, "edges": []}
    graph = Graph.from_json(data)
    fixed = build_bucket_model(graph, 1, [0], advance=1, delay=0)
    assert solve_buckets(fixed, 1.0, 10.0)["verdict"] == "infeasible_in_scoped_window"

    graph = Graph.from_json(data, project_valu_shift=True)
    projected = build_bucket_model(graph, 1, [0], advance=1, delay=0)
    report = solve_buckets(projected, 1.0, 10.0)
    assert report["verdict"] == "feasible_coarse_assignment"
    assert report["group_buckets"] == [0] * 7

    # Five scalar issues leave space for only seven more, so no vector can shift.
    ops.extend({"engine": "alu", "slot": ["+", 110 + j, 100, 101], "cycle": 0} for j in range(5))
    graph = Graph.from_json(data, project_valu_shift=True)
    overfull = build_bucket_model(graph, 1, [0], advance=1, delay=0)
    assert solve_buckets(overfull, 1.0, 10.0)["verdict"] == "infeasible_in_scoped_window"


def test_counted_cutoffs_preserve_resource_columns_and_implications():
    # Two interchangeable sources both precede two interchangeable consumers.
    # Either early consumer requires both early producers. A partial count on
    # the producer side cannot satisfy that implication.
    graph = Graph([0, 0, 1, 1], [{"alu": 1}] * 4, [[], [], [(0, 1), (1, 1)], [(0, 1), (1, 1)]], {"alu": 2})
    model = build_bucket_model(graph, 3, range(3), count_interchangeable=True)
    assert model.counted is not None
    with pytest.raises(ValueError, match="named cutoff"):
        _ = model.thresholds
    assert [len(group) for group in model.counted.members] == [2, 2]
    decoded = assignments(model)
    expected = exhaustive(graph, model)
    assert decoded < expected
    assert {(sum(t == 0 for t in row[:2]), sum(t == 1 for t in row[2:])) for row in decoded} == {
        (sum(t == 0 for t in row[:2]), sum(t == 1 for t in row[2:])) for row in expected
    }


@pytest.mark.parametrize("count_chains", [False, True])
def test_counted_projection_recovers_every_feasible_count_on_four_job_graphs(count_chains):
    edges = list(combinations(range(4), 2))
    for active_edges in product((False, True), repeat=len(edges)):
        preds: list[list[tuple[int, int]]] = [[], [], [], []]
        for (a, b), enabled in zip(edges, active_edges, strict=True):
            if enabled:
                preds[b].append((a, (a + b) % 2))
        graph = Graph([0, 1, 1, 2], [{"alu": 1}, {"alu": 1}, {"alu": 1}, {"flow": 1}], preds, {"alu": 2, "flow": 1})
        for cuts in ((0, 1, 2), (0, 2)):
            control = build_bucket_model(graph, 3, cuts)
            counted = build_bucket_model(
                graph, 3, cuts, count_interchangeable=not count_chains, count_chains=count_chains
            )
            assert counted.counted is not None
            members = counted.counted.members

            def class_counts(row):
                return tuple(sum(counted.ends[row[j]] <= t for j, t in group) for group in members)

            original = assignments(control)
            expanded = assignments(counted)
            assert expanded <= original
            assert {class_counts(row) for row in original} == {class_counts(row) for row in expanded}


def test_counted_default_and_explicit_overrides():
    unit = dict(advance=1, delay=0, bucket_count=8, horizon=8)
    assert use_counted_cutoffs(None, **unit)
    assert not use_counted_cutoffs(False, **unit)
    for broader in (unit | {"bucket_count": 7}, unit | {"advance": None}, unit | {"delay": 1}):
        assert not use_counted_cutoffs(None, **broader)
        assert use_counted_cutoffs(True, **broader)


def test_counted_chains_expand_monotone_nested_sets():
    graph = Graph([0, 1], [{"alu": 1}] * 2, [[], []], {"alu": 1})
    individual = build_bucket_model(graph, 3, range(3))
    counted = build_bucket_model(graph, 3, range(3), count_chains=True)
    assert counted.counted is not None
    assert counted.counted.members == [[(0, 0), (1, 0)], [(0, 1), (1, 1)]]
    expected = exhaustive(graph, individual)
    assert len(expected) == 6
    assert assignments(counted) == {tuple(sorted(row)) for row in expected}


def test_counted_chains_do_not_merge_distinct_named_neighbors():
    graph = Graph([0, 0, 1, 1], [{"alu": 1}] * 4, [[], [], [(0, 1)], [(1, 1)]], {"alu": 2})
    individual = build_bucket_model(graph, 4, range(4))
    counted = build_bucket_model(graph, 4, range(4), count_chains=True)
    assert counted.counted is not None
    assert all(len(members) == 1 for members in counted.counted.members)
    assert assignments(counted) == assignments(individual)


def test_counted_chains_keep_complete_external_implications_and_empty_domains():
    graph = Graph([0, 0, 1, 1], [{"alu": 1}] * 4, [[], [], [(0, 1), (1, 1)], [(0, 1), (1, 1)]], {"alu": 2})
    counted = build_bucket_model(graph, 4, range(4), count_chains=True)
    original = exhaustive(graph, counted)
    assert len(original) > 1
    assert counted.counted is not None
    assert len(counted.counted.members) == 4
    assert all(len(group) == 2 for group in counted.counted.members)
    assert assignments(counted) == {tuple(sorted(row[:2]) + sorted(row[2:])) for row in original}
    empty = build_bucket_model(graph, 1, [], count_chains=True)
    assert not assignments(empty)


@pytest.mark.parametrize(
    ("flags", "cutoffs", "chains"),
    [((), True, False), (("--no-count-interchangeable",), False, False), (("--count-chains",), False, True)],
)
def test_cli_whole_chain_opt_in_keeps_the_per_cutoff_default(tmp_path, monkeypatch, capsys, flags, cutoffs, chains):
    import json
    import sys

    from scripts.research.retiming_buckets import main

    path = tmp_path / "unit.json"
    path.write_text(
        json.dumps(
            {
                "forest_height": 3,
                "batch_size": 8,
                "rounds": 1,
                "instrs": [{"load": [["const", 1, 2]]}],
            }
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "retiming_buckets",
            str(path),
            "--horizon",
            "1",
            "--advance",
            "1",
            "--delay",
            "0",
            "--interior-width",
            "1",
            "--deterministic-time",
            "0.1",
            *flags,
        ],
    )
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["count_interchangeable"] is cutoffs
    assert report["count_chains"] is chains
