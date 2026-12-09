"""Run the native scalar-prefix cases outside the native scheduler process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep


def test_native_scalar_prefix_cases():
    cases = Path(__file__).with_name("native_scalar_prefix_cases.py").resolve()
    root = cases.parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (root / "packages/cpsat_lab", root)))},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
