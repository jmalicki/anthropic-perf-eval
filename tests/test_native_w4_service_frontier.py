"""Source binding and finite drain-enumeration checks."""

import gzip
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(ROOT / "docs/research/native-w4-service-frontier/study.py"))


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_source_all_optional_modes_wholly_middle():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    audit = M["source_middle_audit"](raw)
    assert audit == {
        "start": 4,
        "stop": 879,
        "families": {"select_choice": 256, "cse_sub_active": 67},
        "guards": 323,
        "source_alu_offset": 3239,
        "source_valu_offset": 6177,
        "drain_weighted_upper": 64,
        "core_arithmetic_lanes": 52655,
    }


def test_finite_enumeration_matches_independent_cases():
    frontier = [
        {"threshold": 11, "upper": 40},
        {"threshold": 12, "upper": 33},
        {"threshold": 13, "upper": 23},
        {"threshold": 14, "upper": 14},
        {"threshold": 15, "upper": None},
    ]
    for k in (0, 3, 5):
        actual = {r["shift_count"]: r["relaxation_witness"] for r in M["feasible_pairs"](frontier, k)}
        for s in range(900, 917):
            possible = False
            for v in range(15):
                amax = min([48, 134 - 8 * v] + [r["upper"] for r in frontier if r["threshold"] <= v])
                for dv in range(9):
                    for da in range(25):
                        need = max(0, 8 * s - 7261 - da)
                        if da + 8 * dv <= 64 and v + dv >= 927 - s + k and need <= amax:
                            possible = True
                            break
                    if possible:
                        break
                if possible:
                    break
            assert (s in actual) == possible
            if possible:
                w = actual[s]
                assert w["alu"] + w["drain_alu"] >= 8 * s - 7261
                assert w["valu"] + w["drain_valu"] >= 927 - s + k
                assert w["drain_alu"] + 8 * w["drain_valu"] <= 64


def test_measured_frontier_excludes_only_k5_s916_from_basic_relaxation():
    frontier = [
        {"threshold": 11, "upper": 42},
        {"threshold": 12, "upper": 38},
        {"threshold": 13, "upper": 30},
        {"threshold": 14, "upper": 22},
        {"threshold": 15, "upper": None},
    ]
    for k in range(6):
        baseline = {r["shift_count"] for r in M["feasible_pairs"]([frontier[-1]], k)}
        strengthened = {r["shift_count"] for r in M["feasible_pairs"](frontier, k)}
        assert baseline - strengthened == ({916} if k == 5 else set())
        assert all(s + k <= 920 for s in strengthened)
    assert {r["shift_count"] for r in M["feasible_pairs"](frontier, 5)} == set(range(910, 916))


def test_root_probe_counts_are_exactly_channeled():
    from ortools.sat import cp_model_pb2

    root_probe = runpy.run_path(str(ROOT / "docs/research/native-w4-service-frontier/root_probe.py"))
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    baseline, shifts, extras, _, total, _ = root_probe["make"](raw, "original")
    full, _, _, _, _, _ = root_probe["make"](raw, "full_sum")
    shared, _, _, _, _, k = root_probe["make"](raw, "shared_count")
    assert list(baseline.constraints[: len(source.constraints)]) == list(source.constraints)
    assert list(full.constraints[: len(baseline.constraints)]) == list(baseline.constraints)
    assert list(shared.constraints[: len(baseline.constraints)]) == list(baseline.constraints)
    definition = shared.constraints[-2].linear
    assert dict(zip(definition.vars, definition.coeffs, strict=True)) == {k: 1} | {i: -1 for i in extras}
    assert list(definition.domain) == [0, 0]
    cut = shared.constraints[-1].linear
    assert dict(zip(cut.vars, cut.coeffs, strict=True)) == {total: 1, k: 1}
    assert cut.domain[-1] == 920
    assert len(shifts) == 3816 and len(extras) == 323


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_replay_rejects_tampered_receipts():
    import copy
    import json

    import pytest

    replay = runpy.run_path(str(ROOT / "docs/research/native-w4-service-frontier/replay.py"))["replay"]
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    receipt = json.loads((ROOT / "docs/research/native-w4-service-frontier/frontier-receipt.json").read_text())
    for field, value in (("horizon", 881), ("width", 1)):
        tampered = copy.deepcopy(receipt)
        tampered[field] = value
        with pytest.raises(ValueError, match="geometry"):
            replay(raw, tampered)
    tampered = copy.deepcopy(receipt)
    tampered["frontier"][0]["witnessed"] = None
    with pytest.raises(ValueError, match="witness"):
        replay(raw, tampered)
    for field, value in (("core_lanes", [0]), ("engine_counts", [])):
        tampered = copy.deepcopy(receipt)
        tampered["frontier"][0]["witnessed"][field] = value
        with pytest.raises(ValueError, match="calendar"):
            replay(raw, tampered)
