"""Calendar contraction and local repair using physical operation order."""

from scripts.research.constant_issue_repair import lift_source
from scripts.research.constant_issue_search import CalendarProblem, discover, find_flow_calendar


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


def test_flow_seed_accepts_one_excess_at_the_shorter_horizon():
    source = kernel(
        [
            {"flow": [["add_imm", 8, 0, 5]]},
            {"flow": [["add_imm", 9, 0, 7]]},
        ]
    )
    _, graph = lift_source(source)
    times, report = find_flow_calendar(graph, deterministic_time=0)
    assert times == [0, 0]
    assert report["target_ticks"] == 1
    assert report["status"] == "flow_calendar"
    assert report["calendar_overflow"] == [{"tick": 0, "engine": "flow", "excess": 1}]


def test_flow_seed_rejects_excess_on_other_engines():
    source = kernel(
        [
            {"load": [["load", 8, 0], ["load", 9, 0]]},
            {"load": [["load", 10, 0]]},
        ]
    )
    _, graph = lift_source(source)
    times, report = find_flow_calendar(graph, deterministic_time=0.1)
    assert times is None
    assert report["status"] in ("neighborhoods_exhausted", "budget_exhausted")


def test_complete_cut_ranking_can_use_an_interior_gap():
    source = kernel(
        [
            {"flow": [["add_imm", 8, 0, 5]]},
            {"flow": [["add_imm", 9, 0, 7]]},
            {},
            {"flow": [["add_imm", 10, 0, 9]]},
            {"flow": [["add_imm", 11, 0, 11]]},
        ]
    )
    _, graph = lift_source(source)
    problem = CalendarProblem.from_graph(graph)
    assert all(score > 0 for score, *_ in problem.contractions(edge_width=1))
    times, report = find_flow_calendar(graph, deterministic_time=0)
    assert times == [0, 1, 2, 3]
    assert report["calendar_overflow"] == []
    assert report["calendar_deterministic_time"] == 0
