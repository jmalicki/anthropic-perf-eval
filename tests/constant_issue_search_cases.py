"""Calendar contraction and local repair using physical operation order."""

from scripts.research.constant_issue_search import discover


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
