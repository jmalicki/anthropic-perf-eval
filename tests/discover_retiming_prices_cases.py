"""Sparse LP discovery and independent exact verification."""

from dataclasses import replace
import json
import sys

import pytest

from scripts.research import discover_retiming_prices as discovery
from scripts.research.retiming_calendar import CapacityRow, build_bucket_calendar
from scripts.research.retiming_price_certificate import Certificate, Graph, Price, verify

from retiming_price_certificate_cases import mixed_graph


@pytest.mark.parametrize("coissue", [False, True])
def test_discovers_mixed_resource_certificate(coissue):
    graph = mixed_graph(coissue)
    calendar = build_bucket_calendar(graph, 2, [0])
    result = discovery.discover(graph, calendar, 1.0)
    assert result.solver_status == "optimal" and result.total_slack == pytest.approx(1.0)
    assert result.certificate == Certificate(2, 1, 1, (Price("a", 0, 1), Price("b", 1, 2)))
    assert result.verification == verify(graph, result.certificate)
    assert result.verification is not None and result.verification.deficit == 1


def test_no_certificate_when_coarse_pool_masks_a_tick_overload():
    graph = Graph([0, 0], [{"a": 1}, {"a": 1}], [[], []], {"a": 1}, [(0, 0), (0, 0)])
    coarse = discovery.discover(graph, build_bucket_calendar(graph, 2, []), 1.0)
    assert coarse.solver_status == "optimal" and coarse.total_slack == 0
    assert coarse.certificate is None and coarse.verification is None
    unit = discovery.discover(graph, build_bucket_calendar(graph, 2, [0]), 1.0)
    assert unit.total_slack == pytest.approx(1.0)
    assert unit.verification is not None and unit.verification.status == "capacity_infeasible"


def test_positive_floating_result_requires_exact_certificate(monkeypatch):
    graph = mixed_graph()

    def reject(graph, certificate):
        return replace(verify(graph, certificate), status="inconclusive")

    monkeypatch.setattr(discovery, "verify", reject)
    result = discovery.discover(graph, build_bucket_calendar(graph, 2, [0]), 1.0)
    assert result.total_slack == pytest.approx(1.0)
    assert result.prices_checked == 1
    assert result.certificate is None and result.verification is None


def test_infeasible_precedence_verified_without_lp():
    graph = Graph([2], [{"a": 1}], [[]], {"a": 1})
    calendar = build_bucket_calendar(graph, 2, [0], advance=0)
    result = discovery.discover(graph, calendar, 1.0)
    assert result.solver_status == "skipped_precedence"
    assert result.certificate == Certificate(2, 0, 1, ())
    assert result.verification is not None and result.verification.status == "precedence_infeasible"
    with pytest.raises(ValueError, match="deterministic time"):
        discovery.discover(graph, calendar, 0.0)


def test_rounding_merges_adjacent_intervals_and_keeps_different_weights():
    rows = [
        CapacityRow(bucket, resource, bucket, bucket + 1, [], 0)
        for bucket, resource in [(0, "b"), (0, "a"), (1, "a"), (2, "a"), (3, "a")]
    ]
    assert discovery.rounded_prices(rows, [0.0, -0.4, -0.4, -0.8, 0.01], 5) == (
        Price("a", 0, 2, 1),
        Price("a", 2, 3, 2),
    )


def test_cli_emits_only_verified_standalone_certificate(tmp_path, monkeypatch, capsys):
    graph = mixed_graph()
    source = tmp_path / "graph.json"
    certificate = tmp_path / "prices.json"
    source.write_text(
        json.dumps(
            {
                "cycle": graph.cycles,
                "cost": graph.demand,
                "preds": graph.predecessors,
                "bounds": graph.domains,
                "capacity": graph.capacities,
            }
        )
    )
    args = ["prices", str(source), "--horizon", "2", "--certificate", str(certificate)]
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "0", "0"])
    assert discovery.main() == 1
    assert not certificate.exists()
    assert json.loads(capsys.readouterr().out)["status"] == "unresolved"
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "0", "0", "--interior-width", "1"])
    assert discovery.main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "capacity_infeasible"
    assert receipt["bucket_ends"] == [0, 1]
    assert verify(graph, Certificate.from_json(json.loads(certificate.read_text()))).deficit == 1
