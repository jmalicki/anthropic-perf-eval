"""Check callback-fragment parsing without running CP-SAT."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/cpsat_lab"), str(ROOT / "docs/research/native-proof-strength")]
from overload_flag_ablation import summarize_log


def test_log_events_without_trailing_newlines():
    result = summarize_log(
        ["Initial (model_fingerprint: 0xab12)", "#kCumulative: 5", "Starting subsolver 'main' search"]
    )
    assert result["fingerprints"] == ["0xab12"]
    assert result["cumulative_log_lines"] == ["#kCumulative: 5"]
    assert result["search_phases"] == ["Starting subsolver 'main' search"]
