"""Geometry receipt constraints can be rejected without loading CP-SAT."""

import json
from pathlib import Path

import pytest

from scripts.research.compact_signed_d5 import ALL_ROWS, available_predicates, check_predicate, verify_layout


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mode": "fixed"}, "fixed-root mode"),
        ({"mode": "predicate", "predicate": [0, "b3"]}, "recipe disagrees"),
        ({"adjacent_roots": True}, "adjacent root ports"),
        ({"mode": "lookup", "d7_high_shift": 1}, "require a shifted mode"),
        ({"signed_steps": [31, -12]}, "modeled domains"),
    ],
)
def test_receipt_cannot_claim_a_different_search_space(change, reason):
    path = Path(__file__).resolve().parents[1] / "docs/studies/signed-d5-compact-layout.json"
    with pytest.raises(ValueError, match=reason):
        verify_layout(json.loads(path.read_text()) | change)


def test_predicate_verifier_counts_gates_and_global_complement():
    masks = available_predicates(2)
    for mask, proof in masks.items():
        check_predicate(list(proof), mask, 2)
    with pytest.raises(ValueError, match="gate cost"):
        check_predicate([0, "(b3&b4)"], ALL_ROWS, 2)
    with pytest.raises(ValueError, match="unsupported Boolean gate"):
        check_predicate([1, "(b3+b4)"], ALL_ROWS, 2)


def test_receipt_must_keep_shared_d5_and_native_d7_ports():
    path = Path(__file__).resolve().parents[1] / "docs/studies/signed-d5-compact-layout.json"
    report = json.loads(path.read_text())

    def swapped(*pairs):
        exchange = {a: b for pair in pairs for a, b in (pair, pair[::-1])}
        return report | {"payload_words": [exchange.get(word, word) for word in report["payload_words"]]}

    with pytest.raises(ValueError, match="common payload ports"):
        verify_layout(swapped((12, 13)))
    with pytest.raises(ValueError, match="D7 rows require child ports 6 and 7"):
        verify_layout(swapped(*[(start + lane, start + lane + 6) for start in (8, 20, 44, 56) for lane in (0, 1)]))
