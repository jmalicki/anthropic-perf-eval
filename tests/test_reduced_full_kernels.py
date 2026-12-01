import json

import pytest

from scripts.research.reduced_full_kernels import main, shallow_visits
from solver.count_bounds.replay import ReplayFailure, simulate_samples


def test_shallow_visits_require_both_rounds():
    assert list(shallow_visits(6, 4)) == []
    assert list(shallow_visits(3, 10)) == []
    assert list(shallow_visits(6, 11)) == [3]
    assert list(shallow_visits(6, 12)) == [3, 10]


def test_selected_shapes_and_modes_report_native_provider_and_frame(tmp_path):
    main(
        [
            "--out",
            str(tmp_path),
            "--shape",
            "6",
            "32",
            "7",
            "--shape",
            "4",
            "8",
            "5",
            "--mode",
            "packet",
            "--seed",
            "331",
        ]
    )
    rows = json.loads((tmp_path / "report.json").read_text())
    assert set(rows) == {"h6-b32-r7-packet", "h4-b8-r5-packet"}
    refusal = rows["h4-b8-r5-packet"]
    assert refusal["status"] == "refused" and "32 index words" in refusal["last_error"]
    row = rows["h6-b32-r7-packet"]
    assert row["status"] == "ok"
    assert row["shallow_providers"] == [
        {"round": 3, "depth": 3, "groups": {"packet-parent": 4}},
        {"round": 4, "depth": 4, "groups": {"packet-child": 4}},
    ]
    assert row["slots"]["store"] == 7
    assert 0 < row["peak_live_scratch_words"] <= row["allocated_scratch_words"] <= row["scratch_budget_words"]
    assert row["dataflow_proved"] and row["reference_passed"] and row["write_frame_passed"]
    assert {(sample["abi_words"], sample["seed"]) for sample in row["samples"]} == {(7, 331), (8, 331)}
    assert all(s["index_store_words"] == 24 and s["value_store_words"] == 32 for s in row["samples"])

    # Restore a transient write to the header. Exit comparison alone accepts it.
    kernel = json.loads((tmp_path / row["kernel"]).read_text())
    kernel["instrs"] += [
        {"load": [["const", 1, 0], ["const", 2, 99]]},
        {"load": [["load", 3, 1]]},
        {"store": [["store", 1, 2]]},
        {"store": [["store", 1, 3]]},
    ]
    assert simulate_samples(kernel, seeds=(331,))["cycles"] == row["cycles"] + 4
    with pytest.raises(ReplayFailure, match=r"write footprint differs \(outside=\[0\]"):
        simulate_samples(kernel, seeds=(331,), index_store_words=24)
