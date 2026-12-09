"""Run weighted-landmark checks in an isolated OR-Tools process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


FULL_SOURCE_CASES = (
    "test_native_weighted_landmark_adds_one_unconditional_row",
    "test_optional_work_has_no_drain_claim_and_preserves_source_hint",
    "test_native_delay_receipts_replay_at_each_threshold",
)


# The full-source cases replay archived research inputs (docs/research): deep tier (CLAUDE.md,
# test tiers). The arithmetic cases stay in the shallow tier.
@pytest.mark.parametrize(
    "case",
    [None, *(pytest.param(case, marks=pytest.mark.deep) for case in FULL_SOURCE_CASES)],
    ids=["arithmetic", "mandatory", "optional", "delay_receipts"],
)
def test_weighted_landmark(case):
    root = Path(__file__).resolve().parents[1]
    paths = [root / "docs/research/native-proof-strength", root / "packages/cpsat_lab", root]
    cases = Path(__file__).with_name("native_weighted_landmark_cases.py")
    # The full source checks each fit the test timeout. Run them separately
    # so the outer test does not charge all three against one timeout.
    targets = [str(cases), "-k", f"not ({' or '.join(FULL_SOURCE_CASES)})"] if case is None else [f"{cases}::{case}"]
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", *targets],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))},
        check=True,
    )
