"""Check source ternary sites and the single-arm projection construction."""

import gzip
import runpy
from pathlib import Path

import pytest
from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
STUDY = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/study.py"))


def test_source_discovers_only_exact_three_arm_sites():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    result = STUDY["sites"](raw)
    assert [x["site"] for x in result] == ["28", "50", "2167"]
    p = cp_model_pb2.CpModelProto.FromString(raw)
    next(row for row in p.constraints if row.name == result[0]["source_row"]).linear.domain[:] = [0, 1]
    with pytest.raises(ValueError, match="exactly three"):
        STUDY["sites"](p.SerializeToString())


def test_arm_projection_fixes_only_selected_source_mode():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    site = STUDY["sites"](raw)[0]
    model, _, symbols, _, _, _ = STUDY["build_arm"](raw, site, 2)
    assert not model.validate()
    constraints = model.proto.constraints
    last = constraints[len(constraints) - 1]
    row = last.linear
    assert list(row.vars) == [symbols["guards"][site["indices"][2]].index]
    assert list(row.coeffs) == [1] and list(row.domain) == [1, 1]
    for index in site["indices"].values():
        assert list(model.proto.variables[symbols["guards"][index].index].domain) == [0, 1]


def test_replay_rejects_changed_geometry_arm_set_and_calendar():
    import copy
    import json

    replay = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/replay.py"))["replay"]
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    receipt = json.loads((ROOT / "docs/research/native-w4-mode-ceilings/receipt.json").read_text())
    tampered = copy.deepcopy(receipt)
    tampered["width"] = 3
    with pytest.raises(ValueError, match="geometry"):
        replay(raw, tampered)
    tampered = copy.deepcopy(receipt)
    tampered["arms"].pop()
    with pytest.raises(ValueError, match="arm set"):
        replay(raw, tampered)
    tampered = copy.deepcopy(receipt)
    tampered["arms"][0]["witness"]["core_lanes"] = [0]
    with pytest.raises(ValueError, match="calendar"):
        replay(raw, tampered)


def test_archived_joint_coverage_and_donor_hint():
    import copy
    import json

    coverage = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/coverage.py"))["run"]
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    receipt = json.loads((ROOT / "docs/research/native-w4-mode-ceilings/receipt.json").read_text())
    frontier = json.loads((ROOT / "docs/research/native-w4-service-frontier/frontier-receipt.json").read_text())
    recorded = json.loads((ROOT / "docs/research/native-w4-mode-ceilings/coverage.json").read_text())
    result = coverage(raw, receipt, frontier)
    assert json.loads(json.dumps(result)) == recorded
    assert len(result["single_arm_witness_triples"]) == 7
    assert len(result["observed_triples"]) == 8 and len(result["unobserved_triples"]) == 19
    assert result["incumbent_mode_triple"] == ["flow", "load", "load"]
    bad = copy.deepcopy(receipt)
    bad["width"] = 3
    with pytest.raises(ValueError, match="geometry"):
        coverage(raw, bad, frontier)
