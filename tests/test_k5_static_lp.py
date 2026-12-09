"""Replay K5 LP certificates in an isolated OR-Tools process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep


def test_k5_static_lp():
    root = Path(__file__).resolve().parents[1]
    paths = [root / "docs/research/native-proof-strength", root / "packages/cpsat_lab", root]
    cases = Path(__file__).with_name("k5_static_lp_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))},
        check=True,
    )
