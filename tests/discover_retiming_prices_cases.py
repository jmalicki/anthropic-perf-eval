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


@pytest.fixture
def mixed_input(tmp_path):
    graph = mixed_graph()
    source = tmp_path / "graph.json"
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
    return graph, source


def test_cli_emits_only_verified_standalone_certificate(tmp_path, mixed_input, monkeypatch, capsys):
    graph, source = mixed_input
    certificate = tmp_path / "prices.json"
    args = ["prices", str(source), "--horizon", "2", "--certificate", str(certificate)]
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "0", "0"])
    assert discovery.main() == 1
    assert not certificate.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "unresolved"
    assert report["certificate_file"] is None
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "0", "0", "--interior-width", "1"])
    assert discovery.main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "capacity_infeasible"
    assert receipt["bucket_ends"] == [0, 1]
    assert receipt["certificate_file"] == str(certificate)
    assert verify(graph, Certificate.from_json(json.loads(certificate.read_text()))).deficit == 1


def test_cli_refuses_previous_certificate_for_an_unresolved_rerun(tmp_path, mixed_input, monkeypatch, capsys):
    graph, source = mixed_input
    certificate = tmp_path / "prior.json"
    args = ["prices", str(source), "--horizon", "2", "--certificate", str(certificate)]
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "1", "1"])
    assert discovery.main() == 0
    assert json.loads(capsys.readouterr().out)["certificate_file"] == str(certificate)
    previous = certificate.read_bytes()
    assert verify(graph, Certificate.from_json(json.loads(previous))).deficit == 1
    monkeypatch.setattr(sys, "argv", [*args, "--endpoints", "0", "0"])
    with pytest.raises(SystemExit) as stopped:
        discovery.main()
    assert stopped.value.code == 2
    assert "certificate path already exists" in capsys.readouterr().err
    assert certificate.read_bytes() == previous


@pytest.mark.parametrize("kind", ["direct", "hardlink", "symlink", "dangling"])
def test_cli_refuses_input_aliases_and_dangling_symlinks(kind, tmp_path, mixed_input, monkeypatch, capsys):
    _, source = mixed_input
    contents = source.read_bytes()
    destination = tmp_path / "certificate.json"
    if kind == "direct":
        destination = source
    elif kind == "hardlink":
        destination.hardlink_to(source)
    elif kind == "symlink":
        destination.symlink_to(source.name)
    else:
        destination.symlink_to("missing.json")
    monkeypatch.setattr(sys, "argv", ["prices", str(source), "--horizon", "2", "--certificate", str(destination)])
    with pytest.raises(SystemExit) as stopped:
        discovery.main()
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert ("certificate path already exists" if kind == "dangling" else "aliases the source input") in error
    assert source.read_bytes() == contents
    if kind != "dangling":
        assert destination.samefile(source)
    else:
        assert destination.is_symlink()


def test_cli_exclusive_publication_protects_link_created_during_discovery(tmp_path, mixed_input, monkeypatch, capsys):
    _, source = mixed_input
    contents = source.read_bytes()
    destination = tmp_path / "certificate.json"
    original = discovery.discover

    def install_link_then_verify(graph, calendar, deterministic_time):
        destination.hardlink_to(source)
        return original(graph, calendar, deterministic_time)

    monkeypatch.setattr(discovery, "discover", install_link_then_verify)
    monkeypatch.setattr(sys, "argv", ["prices", str(source), "--horizon", "2", "--certificate", str(destination)])
    with pytest.raises(SystemExit) as stopped:
        discovery.main()
    assert stopped.value.code == 2
    assert "certificate path appeared during discovery" in capsys.readouterr().err
    assert destination.samefile(source)
    assert source.read_bytes() == contents
    assert set(tmp_path.iterdir()) == {source, destination}


def test_discovery_cli_emits_shift_aware_certificate_for_lane_overload(tmp_path, monkeypatch, capsys):
    ops = [{"engine": "valu", "slot": ["vbroadcast", 8 * j, 100], "cycle": 0} for j in range(6)]
    ops.extend({"engine": "valu", "slot": ["^", 48 + 8 * j, 64, 72], "cycle": 1} for j in range(2))
    source, certificate = tmp_path / "slots.json", tmp_path / "prices.json"
    source.write_text(json.dumps({"ops": ops, "edges": []}))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "prices",
            str(source),
            "--horizon",
            "1",
            "--advance",
            "1",
            "--certificate",
            str(certificate),
            "--project-valu-shift",
        ],
    )
    assert discovery.main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["project_valu_shift"] is True
    proof = Certificate.from_json(json.loads(certificate.read_text()))
    assert proof.project_valu_shift is True
    assert proof.prices == (Price("arithmetic lanes", 0, 1),)
    graph = Graph.from_json(json.loads(source.read_text()), project_valu_shift=True)
    assert verify(graph, proof).deficit == 4


def test_try_a_common_dual_denominator_before_generic_rounding():
    assert discovery.price_scales([0.0, -1 / 24, -1 / 3 + 1e-13, -1.0])[:2] == (1, 24)
    assert set(discovery.PRICE_SCALES) <= set(discovery.price_scales([-1 / 24]))
    assert discovery.price_scales([-1 / 127, -1 / 113]) == discovery.PRICE_SCALES
    assert discovery.price_scales([-0.0000111]) == discovery.PRICE_SCALES
