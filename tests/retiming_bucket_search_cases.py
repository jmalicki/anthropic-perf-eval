"""Finite checks for LP-guided search and integer reconstruction."""

import pytest

from scripts.research import retiming_bucket_search as buckets
from scripts.research.retiming_calendar import build_bucket_calendar
from scripts.research.retiming_price_certificate import Graph


def test_feasible_relaxation_and_unit_capacity_witness():
    graph = Graph([0, 1, 1], [{"flow": 1}] * 3, [[], [(0, 1)], [(1, 1)]], {"flow": 1})
    calendar = build_bucket_calendar(graph, 3, [0, 1, 2])
    for lp_budget in (0.0, 0.1):
        result = buckets.search(graph, calendar, buckets.threshold_order(calendar), 0.5, lp_budget=lp_budget)
        assert result["status"] == "tick_capacity_feasible"
        assert result["times"] == [0, 1, 2]
        if lp_budget:
            assert result["lp"]["status"] == "OPTIMAL"
            assert result["lp"]["simplex_iterations"] == 0
            assert result["lp"]["deterministic_time"] == 0.0


def test_coarse_witness_can_exceed_per_tick_capacity():
    # The three jobs fit the two ticks in aggregate. A capacity of three
    # cannot hold any two size-two jobs in one tick.
    graph = Graph([0, 1, 1], [{"A": 2}] * 3, [[], [], []], {"A": 3})
    coarse = build_bucket_calendar(graph, 2, [1])
    result = buckets.search(graph, coarse, buckets.threshold_order(coarse), 0.5, lp_budget=0.1)
    assert result["status"] == "bucket_feasible"
    assert result["tick_overflow_rows_by_resource"] == {"A": 1}

    units = build_bucket_calendar(graph, 2, [0, 1])
    result = buckets.search(graph, units, buckets.threshold_order(units), 0.5, lp_budget=0.1)
    assert result["status"] == "bucket_infeasible"
    assert result["attempts"][-1]["mode"] == "unrestricted"
    assert result["attempts"][-1]["status"] == "INFEASIBLE"
    assert result["times"] is None
    with pytest.raises(ValueError, match="pooled capacity"):
        buckets.verify_assignment(graph, units, [0, 1, 1])


def test_wrong_integral_lp_fix_is_released(monkeypatch):
    # The fixed job consumes one unit at tick zero. The two flexible jobs
    # must place exactly one unit there. x=0,y=1/2 fits the LP, while only
    # x=1,y=0 can be integral. x and y indicate issue by tick zero.
    graph = Graph([0, 1, 0], [{"A": 1}, {"A": 2}, {"A": 1}], [[], [], []], {"A": 2}, [None, None, (0, 0)])
    calendar = build_bucket_calendar(graph, 2, [0, 1])
    x, y = ((calendar.groups.group[i], 0) for i in (0, 1))
    values = {x: 0.0, y: 0.5}
    assert all(sum(weight * values[key] for key, weight in row.terms) <= row.available for row in calendar.capacities)
    monkeypatch.setattr(buckets, "relax", lambda *_: (buckets.Relaxation("OPTIMAL", 0.0, 0, values), 0.0))
    result = buckets.search(graph, calendar, buckets.threshold_order(calendar), 0.5, lp_budget=0.1)
    assert [(attempt["mode"], attempt["status"]) for attempt in result["attempts"]] == [
        ("lp_integral", "INFEASIBLE"),
        ("unrestricted", "OPTIMAL"),
    ]
    assert result["status"] == "tick_capacity_feasible"
    assert result["times"] == [0, 1, 0]


def test_projected_rows_restore_exact_lags_and_check_original_edges():
    graph = Graph([0, 2, 3], [{"flow": 1}] * 3, [[], [(0, 2)], [(1, 1)]], {"flow": 1})
    calendar = build_bucket_calendar(graph, 5, [1, 3, 4])
    result = buckets.search(graph, calendar, buckets.threshold_order(calendar), 0.5, lp_budget=0.1)
    assert result["status"] == "tick_capacity_feasible"
    assert result["times"][0] + 2 <= result["times"][1]
    with pytest.raises(ValueError, match="original dependency"):
        buckets.verify_assignment(graph, calendar, [1, 2, 3])

    impossible = build_bucket_calendar(graph, 3, [1, 2])
    result = buckets.search(graph, impossible, buckets.threshold_order(impossible), 0.5)
    assert result == {"status": "precedence_infeasible", "attempts": [], "times": None}


def test_reduction_preserves_every_projected_implication():
    graph = Graph([0, 1, 2, 4], [{"flow": 1}] * 4, [[], [(0, 1)], [(0, 1)], [(0, 1), (1, 1), (2, 1)]], {"flow": 1})
    calendar = build_bucket_calendar(graph, 8, [0, 1, 2, 4, 6, 7])
    direct = set(calendar.implications())
    reduced = set(buckets.threshold_order(calendar))
    assert reduced < direct

    for source, target in direct:
        pending = [source]
        seen = {source}
        while pending:
            node = pending.pop()
            for a, b in reduced:
                if a == node and b not in seen:
                    pending.append(b)
                    seen.add(b)
        assert target in seen
