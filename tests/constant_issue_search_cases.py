"""Calendar contraction and local repair using physical operation order."""

from collections import Counter
from itertools import combinations_with_replacement, product

import pytest

from scripts.research.cold_native_retiming import calendar_counts, cold_retime
from scripts.research.constant_issue_repair import lift_source
from scripts.research.constant_issue_search import discover, find_flow_calendar, unavoidable_overflow


def kernel(code):
    return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}


def test_local_repair_splits_an_overfull_contraction():
    source = kernel(
        [
            {"load": [["load", 16, 0]]},
            {"alu": [["+", 20, 0, 0]], "load": [["load", 17, 0], ["load", 18, 0]]},
            {"load": [["load", 19, 0]]},
        ]
    )
    result, report = discover(source, deterministic_time=0)
    assert result is None
    assert report["status"] == "budget_exhausted"
    assert report["deterministic_time"] == 0
    assert report["window_solves"] == 0

    result, report = discover(source, deterministic_time=0.5)
    assert result is not None
    assert report["status"] == "recovered"
    assert report["window_solves"] > 0
    assert report["calendar_deterministic_time"] > 0
    assert report["encoding_deterministic_time"] == 0
    assert report["cycles"] == 2
    assert [len(bundle["load"]) for bundle in result["instrs"]] == [2, 2]
    assert sorted(slot[1] for bundle in result["instrs"] for slot in bundle["load"]) == [16, 17, 18, 19]


def test_search_uses_header_checked_literal_alternatives():
    source = kernel(
        [
            {"load": [["load", 16, 0], ["const", 17, 19]], "alu": [["+", 20, 0, 0]]},
            {"load": [["load", 18, 0]]},
        ]
    )
    result, report = discover(source, deterministic_time=0.5)
    assert result is not None
    assert report["cycles"] == 1
    assert report["window_solves"] == 0
    assert report["encoding_attempts"] == 1
    assert report["moves"][0]["operation"] == 1
    assert report["moves"][0]["source_slot"] == ["const", 17, 19]


def test_tight_raw_chain_excludes_one_tick_shorter_horizon():
    source = kernel([{"load": [["const", 7, 24]]}, {"alu": [["+", 8, 7, 7]]}])
    result, report = discover(source, deterministic_time=0.5)
    assert result is None
    assert report["status"] == "tight_path"
    assert report["window_solves"] == 0
    assert report["encoding_attempts"] == 0


def test_dropping_an_empty_tick_does_not_reduce_executed_cycles():
    source = kernel([{"load": [["const", 7, 24]]}, {}, {"alu": [["+", 8, 7, 7]]}])
    result, report = discover(source, deterministic_time=0.5)
    assert result is None
    assert report["status"] == "neighborhoods_exhausted"
    assert report["window_solves"] == 0


def test_cold_report_distinguishes_counted_empty_rows_from_inactive_rows():
    rows = [{}, {"alu": []}, {"load": [["const", 7, 24]]}]
    assert calendar_counts(rows) == {"cycles": 2, "calendar_rows": 3, "counted_empty_rows": 1, "inactive_rows": 1}
    with pytest.raises(ValueError, match="execute in 883 cycles"):
        cold_retime(kernel(rows))
    with pytest.raises(ValueError, match="machine's scratch limit"):
        cold_retime(kernel(rows) | {"relaxed_scratch": {}})
    with pytest.raises(ValueError, match="height 10, batch 256 and 16 rounds"):
        cold_retime(kernel(rows) | {"batch_size": 32})


def test_flow_seed_checks_the_kind_of_excess():
    source = kernel([{"flow": [["add_imm", 8, 0, 5]]}, {"flow": [["add_imm", 9, 0, 7]]}])
    _, graph = lift_source(source)
    times, report = find_flow_calendar(graph, deterministic_time=0)
    assert times == [0, 0]
    assert report["target_ticks"] == 1
    assert report["status"] == "flow_calendar"
    assert report["calendar_overflow"] == [{"tick": 0, "engine": "flow", "excess": 1}]

    source = kernel([{"load": [["load", 8, 0], ["load", 9, 0]]}, {"load": [["load", 10, 0]]}])
    _, graph = lift_source(source)
    times, report = find_flow_calendar(graph, deterministic_time=0)
    assert times is None
    assert report["status"] == "budget_exhausted"


def test_interval_work_bound_preserves_all_possible_improvements():
    intervals = [(lo, hi) for lo in range(3) for hi in range(lo, 3)]
    for jobs in combinations_with_replacement(intervals, 4):
        assignments = list(product(*(range(lo, hi + 1) for lo, hi in jobs)))
        for prices in ((1, 1, 1), (3, 2, 1), (1, 2, 3), (3, 1, 2)):
            optimum = min(
                sum(prices[t] * max(0, assignment.count(t) - 1) for t in range(3)) for assignment in assignments
            )
            assert unavoidable_overflow(Counter(jobs), 1, prices) <= optimum


def test_disjoint_intervals_and_weighted_overflow():
    assert unavoidable_overflow({(0, 0): 3, (2, 2): 3}, 2, [2, 1, 3]) == 5
    assert unavoidable_overflow({(0, 1): 3, (1, 1): 1}, 2, [1, 2]) == 0


def test_search_skips_unimprovable_flow_windows():
    source = kernel([{"flow": [["vselect", 32, 0, 8, 16]]}, {"flow": [["vselect", 40, 0, 8, 16]]}])
    result, report = discover(source, deterministic_time=0.5, screen_windows=True)
    assert result is None
    assert report["screened_windows"] > 0
    assert report["window_solves"] == 0
    assert report["status"] == "neighborhoods_exhausted"
