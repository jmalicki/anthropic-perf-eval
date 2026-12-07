"""Receipt checks that do not construct a source model or run a solver."""

import json
from pathlib import Path

import pytest


@pytest.fixture
def matched_receipt(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/native-proof-strength"
    for directory in (root / "packages/cpsat_lab", study):
        monkeypatch.syspath_prepend(str(directory))
    from flow_shifted_window import check_root_receipt

    receipt = json.loads((study / "flow-shifted-window-receipt.json").read_bytes())
    digests = {label: receipt["root"]["report"][label]["sha256"] for label in ("baseline", "candidate")}
    return receipt, digests, check_root_receipt


def test_root_receipt_accepts_complete_archive(matched_receipt):
    receipt, digests, check = matched_receipt
    check(receipt["root"], digests)


def test_root_receipt_rejects_missing_root(matched_receipt):
    receipt, digests, check = matched_receipt
    del receipt["root"]
    with pytest.raises(ValueError, match="missing matched root receipt"):
        check(receipt.get("root"), digests)


@pytest.mark.parametrize(
    ("field", "altered"),
    [
        ("upper", {"makespan": 883, "flow_window_max_offset": 0}),
        ("upper", {"makespan": 882, "flow_window_max_offset": 1}),
        ("stage", "presolve"),
        ("fixes", {"c1": 0}),
        ("projections", ["makespan", "flow_window_max_offset"]),
    ],
)
def test_root_receipt_rejects_changed_query_without_changed_digest(matched_receipt, field, altered):
    receipt, digests, check = matched_receipt
    receipt["root"]["report"][field] = altered
    with pytest.raises(ValueError, match="root query metadata changed"):
        check(receipt["root"], digests)


@pytest.mark.parametrize("area", ["report", "domains"])
@pytest.mark.parametrize("label", ["baseline", "candidate"])
def test_root_receipt_rejects_missing_arm(matched_receipt, area, label):
    receipt, digests, check = matched_receipt
    del receipt["root"][area][label]
    with pytest.raises(ValueError, match=f"missing {label} root arm"):
        check(receipt["root"], digests)
