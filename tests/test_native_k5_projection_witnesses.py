"""Replay and audit source-bound K5 startup projection witnesses."""

import gzip
import json
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "docs/research/native-w4-mode-ceilings"
REPLAY = runpy.run_path(str(STUDY / "k5_replay.py"))["replay"]
REPAIR = runpy.run_path(str(STUDY / "k5_repair.py"))


def read_inputs():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    with gzip.open(STUDY / "k5-mode-cases.jsonl.gz", "rt") as f:
        original = list(f)
    with gzip.open(STUDY / "k5-repaired-cases.jsonl.gz", "rt") as f:
        repaired = list(f)
    return raw, original, repaired


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_all_81_repaired_witnesses_and_source_bit_changes():
    raw, original, repaired = read_inputs()
    result = REPLAY(raw, repaired, original)
    assert result["cases_checked"] == 81
    assert (result["projected_k_min"], result["projected_k_max"]) == (5, 5)
    assert result["alu_counts_by_v"] == {"12": {35: 24, 36: 2, 37: 1}, "13": {27: 26, 28: 1}, "14": {19: 27}}


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_release_choice_replay_distinguishes_selected_and_issued_ternary_alu():
    raw, _, _ = read_inputs()
    study = runpy.run_path(str(STUDY / "k5_release_choice.py"))
    result = study["report"](raw, (STUDY / "k5-repaired-cases.jsonl.gz").read_bytes())
    assert result == json.loads((STUDY / "k5-release-choice.json").read_bytes())
    for case, (vectors, compulsory, total) in zip(
        result["endpoint_examples"], ((12, 35, 36), (14, 19, 20)), strict=True
    ):
        assert case["modes"] == [0, 2, 0]
        assert case["v4"] == vectors
        assert case["compulsory_alu"] == compulsory
        assert case["early_ternary_alu"] == {"c50": 2}
        assert case["total_alu"] == case["required_total_alu"] == total
        assert case["eligible"]
    assert result["selected_ternary_alu_outside_startup"] == {"c2167": 27, "c28": 27, "c50": 18}


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_replay_rejects_missing_or_changed_cases():
    raw, original, repaired = read_inputs()
    bad = list(repaired)
    header = json.loads(bad[0])
    header["width"] = 3
    bad[0] = json.dumps(header)
    with pytest.raises(ValueError, match="geometry"):
        REPLAY(raw, bad, original)
    with pytest.raises(ValueError, match="incomplete or duplicated"):
        REPLAY(raw, repaired[:-1], original)
    bad = list(repaired)
    first = json.loads(bad[1])
    first["changed_source_bits"][0]["name"] = "not_the_source_name"
    bad[1] = json.dumps(first)
    with pytest.raises(ValueError, match="changed source bit details"):
        REPLAY(raw, bad, original)


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_repair_producer_reconstructs_first_archived_case():
    raw, original, repaired = read_inputs()
    state = REPAIR["prepare"](raw)
    produced = REPAIR["repair_one"](state, json.loads(original[1]))
    assert produced == json.loads(repaired[1])


@pytest.mark.parametrize(
    ("location", "field", "value", "message"),
    [
        (0, "width", 5, "original receipt geometry"),
        (0, "sites", [0, 1, 2], "original receipt ternary"),
        pytest.param(0, "source_mode_indices", [[0], [1], [2]], "original receipt ternary", marks=pytest.mark.deep),
        (1, "status", "INFEASIBLE", "original receipt contains"),
        pytest.param(1, "alu", -99, "original receipt service count", marks=pytest.mark.deep),
    ],
)
def test_original_comparison_metadata_cannot_be_forged(location, field, value, message):
    raw, original, repaired = read_inputs()
    bad = list(original)
    row = json.loads(bad[location])
    row[field] = value
    bad[location] = json.dumps(row)
    with pytest.raises(ValueError, match=message):
        REPLAY(raw, repaired, bad)
