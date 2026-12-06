"""Check source-window last-writer proof without invoking a solver."""

import gzip
import hashlib
import json
from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/research/shifted_overlay.py"


def test_all_predicates_orders_and_restoration():
    check = run_path(str(SCRIPT))["check_versions"]
    assert check() == {
        "predicate_pairs": 16,
        "write_orders": 2,
        "checked_cases": 32,
        "overlay_lower_bound": 1,
    }
    with pytest.raises(ValueError, match="bad result last writer"):
        check(overlay=False)
    with pytest.raises(ValueError, match="protected memory was not restored"):
        check(restore=False)


def test_store_grant_preserves_all_other_engine_floors():
    floor = run_path(str(SCRIPT))["fixed_engine_floor"]
    source = (
        SCRIPT.parents[2]
        / "docs/research/shifted-overlay/native-seven-field-replay.json"
    )
    data = source.read_bytes()
    assert (
        hashlib.sha256(data).hexdigest()
        == "0e0a38ed716b5abb9bd34f49b405bfa9a2d27933c4b786483c0c388c703e5c9c"
    )
    issues = json.loads(data)["issues"]
    result = floor(issues, 512)
    assert result["remaining_issues"]["store"] == 1202
    assert result["engine_floors"] == {
        "alu": 893,
        "valu": 860,
        "load": 895,
        "flow": 923,
        "store": 601,
    }
    assert result["floor"] == 923
    with pytest.raises(ValueError, match="invalid store grant"):
        floor(issues, 1715)


def test_signed_physical_counts_and_slack(tmp_path):
    compare = run_path(str(SCRIPT))["compare_tapes"]
    left, right = tmp_path / "left.gz", tmp_path / "right.gz"
    left.write_bytes(
        gzip.compress(json.dumps([{"alu": [["+"]], "flow": [["select"]]}]).encode())
    )
    right.write_bytes(
        gzip.compress(json.dumps([{"valu": [["+"]], "load": [["vload"]]}]).encode())
    )
    result = compare([left, right], 1)
    assert result["delta_second_minus_first"] == {
        "alu": -1,
        "valu": 1,
        "load": 1,
        "flow": -1,
        "store": 0,
    }
    assert result["delta_pooled_arithmetic"] == 7
    assert result["arms"][1]["pooled_arithmetic_slack"] == 52
    with pytest.raises(ValueError, match="positive horizon"):
        compare([left, right], 0)
    right.write_bytes(gzip.compress(json.dumps([10, [{"valu": [["+"]]}]]).encode()))
    logical = compare([left, right], 1, logical_second=True)
    assert logical["arms"][1]["logical_scratch_words"] == 10
    assert logical["arms"][1]["issues"]["valu"] == 1
