"""Keep OR-Tools out of the main test process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep


def test_native_expanded_affine():
    root = Path(__file__).resolve().parents[1]
    paths = [root, root / "packages/cpsat_lab", root / "docs/research/native-proof-strength"]
    cases = Path(__file__).with_name("native_expanded_affine_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))},
        check=True,
    )
