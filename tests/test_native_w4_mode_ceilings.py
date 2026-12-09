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


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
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


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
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


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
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


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_archived_witnesses_match_current_producer_schema(monkeypatch):
    import copy
    import json

    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    receipt = json.loads((ROOT / "docs/research/native-w4-mode-ceilings/receipt.json").read_text())
    sites = STUDY["sites"](raw)
    model, source, symbols, terms, _, _ = STUDY["build"](raw, 0)
    for row in receipt["arms"]:
        values = list(bytes.fromhex(row["witness"]["assignment_hex"]))
        produced = STUDY["make_witness"](model, source, symbols, terms, values, sites)
        assert produced == row["witness"]
        site_index = next(i for i, site in enumerate(sites) if site["site"] == row["site"])
        assert produced["mode_triple"][site_index] == row["arm"]
    generated = copy.deepcopy(receipt)
    for row in generated["arms"]:
        values = list(bytes.fromhex(row["witness"]["assignment_hex"]))
        row["witness"] = STUDY["make_witness"](model, source, symbols, terms, values, sites)
    replay = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/replay.py"))["replay"]
    replay_module = replay.__globals__["M"]
    # The real replayer separately verifies the selected arm. Reuse the equivalent
    # unconditioned base model here to avoid rebuilding it nine times in this test.
    monkeypatch.setitem(replay_module, "build_arm", lambda *args: (model, source, symbols, terms, None, None))
    replay(raw, generated)
    coverage = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/coverage.py"))["run"]
    frontier = json.loads((ROOT / "docs/research/native-w4-service-frontier/frontier-receipt.json").read_text())
    assert len(coverage(raw, generated, frontier)["observed_triples"]) == 8


def test_receipt_creation_is_exclusive(tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text("sentinel")
    with pytest.raises(FileExistsError):
        STUDY["write_receipt"](tmp_path, {"arms": []})
    assert path.read_text() == "sentinel"


def test_replay_rejects_validated_assignment_with_thirteen_valu(monkeypatch):
    import hashlib
    from types import SimpleNamespace

    replay = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/replay.py"))["replay"]
    m = replay.__globals__["M"]
    raw = b"source"
    site_defs = [
        {"site": str(i), "indices": {0: 3 * i, 1: 3 * i + 1, 2: 3 * i + 2}, "source_row": f"row{i}"} for i in range(3)
    ]
    monkeypatch.setitem(m, "SHA", hashlib.sha256(raw).hexdigest())
    monkeypatch.setitem(m, "sites", lambda _: site_defs)
    monkeypatch.setitem(
        m,
        "build_arm",
        lambda *args: (object(), None, None, {"cumul_alu": [], "cumul_valu": [SimpleNamespace(index=0)]}, None, None),
    )
    monkeypatch.setitem(m, "check_assignment", lambda *args: None)
    receipt = {
        "source_sha256": m["SHA"],
        "horizon": 882,
        "width": 4,
        "arms": [
            {
                "site": s["site"],
                "arm": arm,
                "source_choice_index": s["indices"][i],
                "source_exact_one": s["source_row"],
                "status": "OPTIMAL",
                "upper": 14,
                "witness": {"assignment_hex": "0d"},
            }
            for s in site_defs
            for i, arm in enumerate(("load", "flow", "alu"))
        ],
    }
    with pytest.raises(ValueError, match="fourteen VALU"):
        replay(raw, receipt)
