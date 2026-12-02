import json
import os
from pathlib import Path

import pytest

from scripts.public_kernel_archive import verify_program
from scripts.research.blind_reduced_kernel import Kernel, Port, scalar_binary, schedule
from scripts.research.demanded_packet_select import SelectView, select_views
from scripts.research.frozen_packet_splice import study
from scripts.research.frozen_region import FrozenRegion, ScratchPort
from scripts.research.reduced_exact import BASE, extract, solve
from solver.count_bounds.issue_window import IssueWindow


def test_frozen_region_sees_old_word_in_writer_bundle():
    tape = [
        {"load": [("const", 40, 7), ("const", 60, 9)]},
        {"load": [("load", 50, 40)], "alu": [("^", 70, 50, 1)]},
        {"alu": [("^", 71, 50, 1)], "load": [("const", 50, 8), ("const", 40, 11)]},
        {"alu": [("^", 72, 50, 1), ("^", 73, 60, 1)]},
    ]
    ref = (1, "load", 0)
    region = FrozenRegion(tape, [ref], start=1, stop=3)
    assert list(region.live_ins()) == [ScratchPort(40, (0, "load", 0), (ref,), 1, 2)]
    assert list(region.live_outs()) == [ScratchPort(50, ref, ((2, "alu", 0),), 1, 1)]
    assert region.window.outside == ({"alu": 1}, {"alu": 1, "load": 2})
    assert 60 not in region.outside_scratch(100)  # Live through the anchors.
    assert 61 in region.outside_scratch(100)
    assert list(region.donor_bounds(tape)) == [(1, 1)]


@pytest.mark.deep
def test_donor_memory_movement_stops_at_store_commit():
    tape = [
        {"store": [("store", 1, 2)]},
        {"load": [("load", 20, 3)], "store": [("store", 1, 2)]},
        {},
    ]
    ref = (1, "load", 0)
    region = FrozenRegion(tape, [ref], start=0, stop=3, terminal_words=[20])
    assert region.store_epochs == (0, 1, 2, 2)
    assert list(region.live_outs()) == [ScratchPort(20, ref, ((3, "exit", 0),), 0, 2)]
    ops, edges = extract(tape, {"slots": [ref]})
    bounds = list(region.donor_bounds(tape))
    assert bounds == [(1, 1)]
    assert solve(ops, edges, BASE, 5, issue_window=region.window, bounds=bounds)["times"] == [1]
    assert solve(ops, edges, BASE, 5, issue_window=region.window, bounds=bounds, fixed_times=[0]) == {
        "status": "INFEASIBLE"
    }


def test_demanded_view_infers_a_common_position_for_each_pair():
    assert list(select_views([12, 14, 16, 18], [30, 32, 34, 36])) == [
        SelectView(29, 11, (1, 3, 5, 7)),
        SelectView(30, 12, (0, 2, 4, 6)),
    ]
    assert list(select_views([0, 2, 4, 6], [30, 32, 34, 36])) == [
        SelectView(30, 0, (0, 2, 4, 6)),
    ]
    assert list(select_views([0, 1, 2, 3], [30, 32, 34, 36])) == []


@pytest.mark.deep
def test_public_880_even_packet_frozen_calendar():
    path = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not path.exists():
        pytest.skip("set PUBLIC_880_TAPE to the verified local donor capture")
    data = json.loads(path.read_text())
    spec = json.loads(Path("scripts/research/reduced_880_even.json").read_text())
    verify_program(data, {"program_sha256": spec["program_sha256"]})
    result = study(data["instrs"], spec, 5, cases=2)
    assert result["anchors"] == [37, 52]
    assert result["native"] == result["donor_reschedule"]
    assert result["native"]["times"] == [37, 38, 38, 39, 39, 40, 40, 41, 51]
    assert [result["inputs"][f"{port}0"]["first_issue"] for port in "psb"] == [37, 35, 51]
    for lane, slack in enumerate(((0, 3), (2, 2), (0, 1), (1, 0))):
        root, child = (result["outputs"][f"{port}{lane}"] for port in "xc")
        assert (root["readers"][0][0], root["last_issue"]) == (42, 41)
        assert (child["readers"][0][0], child["first_issue"], child["last_issue"]) == (52, 51, 51)
        assert (root["slack"][0]["earlier"], root["slack"][0]["later"]) == slack
        assert child["same_bundle_old_readers"][0][0] == 51
        assert (child["slack"][0]["earlier"], child["slack"][0]["later"]) == (0, 0)
    assert {pc for pc, slots in result["free_issue"].items() if slots["load"]} == set(range(37, 41))
    assert {pc for pc, slots in result["free_issue"].items() if slots["alu"]} == set(range(38, 42))
    assert {pc for pc, slots in result["free_issue"].items() if slots["flow"]} == {51}
    for controls in result["menus"].values():
        assert controls["frozen"]["status"] == "INFEASIBLE"
        assert controls["no_outside_issue"]["status"] == "INFEASIBLE"
        assert controls["four_flow_no_outside_issue"]["issue_counts"][51] == {"flow": 4}
    assert result["menus"]["packet_with_scalar_mux"]["four_flow_with_outside_issue"]["status"] == "OPTIMAL"
    assert result["menus"]["inferred"]["four_flow_with_outside_issue"]["status"] == "INFEASIBLE"
    vector = result["demanded_vector"]
    assert vector["status"] == "OPTIMAL"
    assert vector["view"] == {"dest": 914, "predicate": 16, "offsets": (0, 2, 4, 6)}
    assert vector["packet_bases"] == [961, 963, 965, 967]
    assert vector["packet_scratch_words"] == 14
    assert vector["select_issue"] == 51 and vector["span"] == 15
    assert vector["rejected_views"][0]["status"] == "OUTSIDE_SCRATCH_CONFLICT"
    assert vector["rejected_views"][0]["word"] == 913
    assert vector["physical_proof"]["outside_reads"] > 100000
    assert vector["replay"]["cases"] == 2 and vector["replay"]["cycles"] == 880


def test_forwarded_input_has_no_output_write_window():
    kernel = Kernel()
    kernel.inputs["forwarded"] = [0]
    kernel.outputs = (Port("forwarded", 1),)
    with pytest.raises(ValueError, match="requires a fragment writer"):
        schedule(kernel, BASE, 5, output_windows={("forwarded", 0): (0, 1)})


@pytest.mark.deep
def test_fixed_issue_times_preserve_idle_cycles():
    ops = [{"engine": "alu"}] * 3
    result = solve(ops, [], BASE, 5, fixed_times=[0, 2, 2])
    assert result["times"] == [0, 2, 2]
    assert result["upper_bound"] == 3


@pytest.mark.deep
@pytest.mark.parametrize("window_kind", ["input", "output"])
def test_choice_horizon_reaches_late_port_window(window_kind):
    kernel = Kernel()
    kernel.inputs["incoming"] = [0]
    incoming = Port("incoming", 1)
    first = scalar_binary(kernel, "first", "^", incoming, incoming)
    second = scalar_binary(kernel, "second", "^", first, first)
    kernel.outputs = (first, second)
    windows = (
        {"input_windows": {("incoming", 0): (5, 5)}}
        if window_kind == "input"
        else {"output_windows": {("first", 0): (5, 5)}}
    )
    result, plan = schedule(kernel, BASE, 5, workers=1, **windows)
    assert result == {"status": "OPTIMAL", "lower": 7, "cycles": 7}
    assert sorted(issue for slots in plan.values() for issue, _ in slots) == [5, 6]

    bounded, plan = schedule(kernel, BASE, 5, workers=1, issue_window=IssueWindow(0, ({},) * 5), **windows)
    assert bounded == {"status": "INFEASIBLE"}
    assert plan is None


@pytest.mark.deep
@pytest.mark.parametrize("timing", [{"fixed_times": [2]}, {"bounds": [(2, 2)]}])
def test_fixed_dag_horizon_reaches_late_single_issue(timing):
    result = solve([{"engine": "alu"}], [], BASE, 5, **timing)
    assert result["times"] == [2]
    assert result["lower_bound"] == result["upper_bound"] == 3


@pytest.mark.deep
@pytest.mark.parametrize(
    "timing, expected",
    [
        ({}, [0, 4, 8]),
        ({"bounds": [(5, 5), (0, 20), (0, 20)]}, [5, 9, 13]),
    ],
)
def test_fixed_dag_horizon_retains_dependency_gaps(timing, expected):
    ops = [{"engine": "alu"}] * 3
    edges = [(0, 1, 4), (1, 2, 4)]
    result = solve(ops, edges, BASE, 5, **timing)
    assert result["times"] == expected
    assert result["lower_bound"] == result["upper_bound"] == expected[-1] + 1
