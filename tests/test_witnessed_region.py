"""Finite certificates and fallback behaviour of the instance-driven region solver."""

import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from solver.witnessed_region import analyse, validate, witness

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs/research/adaptive-retiming/instances"


def dual():
    return json.loads((FIXTURES / "dual_channel.json").read_text())


def test_capacity_neighbour_is_chosen_and_bound_is_tight():
    instance = dual()
    instance["goal"]["pressure"] = {"tick": 0, "resource": "dual"}
    report, selected = analyse(instance)
    validate(instance, selected)
    assert report["consumer_time_in_supplied_envelope"] == {"lower": 1, "upper": 1}
    assert report["minimum_collateral_for_deadline"]["value"] == 2
    assert [step["widen"]["kind"] for step in report["steps"][:-1]] == ["precedence", "capacity"]
    assert report["steps"][1]["widen"]["columns"] == [{"tick": 0, "resource": "dual", "load": 2, "capacity": 1}]
    assert report["transfer"] == "unchecked"


@pytest.mark.parametrize("deadline, status", [(0, "INFEASIBLE"), (2, "OPTIMAL")])
def test_deadline_infeasible_or_source_already_sufficient(deadline, status):
    instance = dual()
    instance["goal"]["deadline"] = deadline
    report, plan = analyse(instance)
    assert len(report["steps"]) == 1
    assert report["minimum_collateral_for_deadline"]["status"] == status
    assert report["changed_sites"] == {}
    assert plan == witness(instance)


def test_incumbent_capacity_violation_is_rejected():
    instance = dual()
    instance["capacities"]["dual"] = 0
    with pytest.raises(ValueError, match="capacity"):
        analyse(instance)


def test_finite_budget_retains_source_and_does_not_prove_exclusion():
    instance = dual()
    report, plan = analyse(instance, limit=0.0)
    assert report["minimum_collateral_for_deadline"]["status"] == "UNKNOWN"
    assert plan == witness(instance)
    assert report["consumer_time_in_supplied_envelope"]["upper"] == 2


def test_nonintegral_deadline_is_rejected():
    instance = dual()
    instance["goal"]["deadline"] = 1.5
    with pytest.raises(TypeError, match="deadline must be an integer tick"):
        analyse(instance)


def test_nonintegral_pressure_tick_is_rejected():
    instance = dual()
    instance["goal"]["pressure"] = {"tick": 0.5, "resource": "dual"}
    with pytest.raises(ValueError, match="pressure hint"):
        analyse(instance)


def test_real_generic_instance_solves_without_machine_importer():
    instance = json.loads(gzip.decompress((FIXTURES / "graded895_883_885.json.gz").read_bytes()))
    report, plan = analyse(instance)
    assert report["consumer_time_in_supplied_envelope"] == {"lower": 884, "upper": 884}
    assert plan["ssa/13398"]["form"] == "packed"
    assert plan["native/883/1"]["form"] == "scalar"


def test_external_semantic_failure_is_rejected():
    instance = dual()
    with pytest.raises(ValueError, match="selected schedule fails"):
        analyse(instance, boundary_check=lambda baseline, selected: baseline == selected)


def test_stored_machine_replays_the_checked_in_kernel(tmp_path):
    fixture = tmp_path / "instance.json"
    fixture.write_bytes(gzip.decompress((FIXTURES / "graded895_883_885.json.gz").read_bytes()))
    out = tmp_path / "selected.json"
    archive = ROOT / "docs/research/897-witness/kernel.json.gz"
    command = [
        sys.executable,
        str(FIXTURES.parent / "region_example.py"),
        "stored-machine",
        str(fixture),
        "--wrapped-kernel",
        str(archive),
        "--out-kernel",
        str(out),
    ]
    completed = subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=30)
    report = json.loads(completed.stdout)
    assert report["selected_time"] == 884
    assert report["transfer"] == "independently checked"
    original = json.loads(gzip.decompress(archive.read_bytes()))["instrs"][1:-1]
    selected = json.loads(out.read_bytes())["instrs"]
    assert len(selected) == len(original) == 895
    assert selected[:883] == original[:883]
    assert selected[886:] == original[886:]
    assert selected[883:886] != original[883:886]
