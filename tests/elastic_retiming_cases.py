"""Exercise CP-selected movement on small exact scheduling models."""

from collections import Counter
from itertools import combinations, product

import pytest

from scripts.research.elastic_retiming import build_elastic, checked_clocks, solve_elastic
from scripts.research.retiming_price_certificate import Graph


def test_departure_limit_allows_solver_to_choose_either_group():
    graph = Graph([1, 1], [{"flow": 1}] * 2, [[], []], {"flow": 1})
    impossible = build_elastic(graph, 2, outer=(1, 0), inner=(0, 0), hint=[1, 1], release_limit=0)
    assert solve_elastic(graph, impossible, 0.1, 10)[1]["status"] == "INFEASIBLE"
    model = build_elastic(graph, 2, outer=(1, 0), inner=(0, 0), hint=[1, 1], release_limit=1)
    clocks, result = solve_elastic(graph, model, 0.1, 10)
    assert sorted(clocks) == [0, 1]
    assert result["early_departures"] == 1 and result["late_departures"] == 0
    assert result["departure_lower_bound"] == 1
    assert checked_clocks(graph, model, [0, 1]) == [0, 1]
    assert checked_clocks(graph, model, [1, 0]) == [1, 0]


def test_asymmetric_outer_and_forced_departures():
    graph = Graph(
        [0, 0, 1],
        [{"flow": 1}, {"flow": 1}, {"load": 1}],
        [[], [], [(0, 1)]],
        {"flow": 1, "load": 1},
        [(0, 0), (1, 2), None],
    )
    model = build_elastic(graph, 3, outer=(0, 1), inner=(0, 0), hint=[0, 0, 0])
    clocks, result = solve_elastic(graph, model, 0.1, 10)
    assert clocks == [0, 1, 1]
    assert result["early_departures"] == 0 and result["late_departures"] == 1
    assert result["departure_lower_bound"] == 1
    with pytest.raises(ValueError, match="propagated domains"):
        checked_clocks(graph, model, [0, 0, 1])


@pytest.mark.parametrize("inner", [(0, 0), (1, 0), (0, 1)])
def test_elastic_exact_optimum_matches_small_enumerated_dags(inner):
    source = [0, 1, 1]
    demands = [{"flow": 1}, {"flow": 1}, {"load": 1}]
    cp = {"flow": 1, "load": 1}
    edges = list(combinations(range(3), 2))
    for active in product((False, True), repeat=len(edges)):
        preds = [[], [], []]
        for (a, b), active_edge in zip(edges, active, strict=True):
            if active_edge:
                preds[b].append((a, 1))
        graph = Graph(source, demands, preds, cp)
        model = build_elastic(graph, 3, outer=(1, 1), inner=inner)
        costs = []
        for times in product(range(2), range(3), range(3)):
            if any(times[a] + lag > times[b] for b, rel in enumerate(preds) for a, lag in rel):
                continue
            usage = Counter((times[i], key) for i, row in enumerate(demands) for key in row)
            if all(value <= cp[engine] for (_, engine), value in usage.items()):
                costs.append(
                    sum(t < src - inner[0] or t > src + inner[1] for t, src in zip(times, source, strict=True))
                )
        _, result = solve_elastic(graph, model, 0.2, 10)
        if costs:
            assert result["status"] == "OPTIMAL"
            assert result["early_departures"] + result["late_departures"] == min(costs)
        else:
            assert result["status"] == "INFEASIBLE"


def test_saturation_replay_rejects_unproved_steps_and_reproduces_overload():
    from scripts.research.saturated_issue_windows import Window, verify_saturation

    graph = Graph(
        [1, 1, 0],
        [{"flow": 1}, {"flow": 1, "alu": 1}, {"alu": 1}],
        [[], [], []],
        {"flow": 1, "alu": 1},
        [(1, 1), (0, 1), (0, 0)],
    )
    overload = Window("alu", 0, 1)
    result = verify_saturation(graph, 2, (1, 0), [[Window("flow", 1, 2)]], overload)
    assert result["status"] == "INFEASIBLE" and result["deficit"] == 1
    with pytest.raises(ValueError, match="not saturated"):
        verify_saturation(graph, 2, (1, 0), [[Window("flow", 0, 1)]], overload)
    with pytest.raises(ValueError, match="final window"):
        verify_saturation(graph, 2, (1, 0), [], overload)


def test_cli_verifies_output_and_never_replaces_existing_tape(tmp_path, monkeypatch, capsys):
    import json
    import sys

    from scripts.research.elastic_retiming import main

    source, output = tmp_path / "input.json", tmp_path / "output.json"
    source.write_text(
        json.dumps(
            {
                "forest_height": 3,
                "batch_size": 8,
                "rounds": 1,
                "instrs": [{"load": [["const", 1, 2]]}, {"load": [["const", 2, 3]]}],
            }
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "elastic_retiming",
            str(source),
            "--horizon",
            "1",
            "--outer",
            "1",
            "0",
            "--inner",
            "0",
            "0",
            "--release-limit",
            "1",
            "--deterministic-time",
            "0.1",
            "--write-kernel",
            str(output),
        ],
    )
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ticks"] == report["early_departures"] == 1
    assert report["output_sha256"]
    original_output = output.read_bytes()
    with pytest.raises(FileExistsError):
        main()
    assert output.read_bytes() == original_output
