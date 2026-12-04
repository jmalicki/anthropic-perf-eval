"""Run the native threshold objective checks outside the native scheduler process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.deep
def test_threshold_objective():
    root = Path(__file__).resolve().parents[1]
    package = str(root / "packages/cpsat_lab")
    paths = [package, str(root), os.environ.get("PYTHONPATH", "")]
    child_env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))}
    subprocess.run(
        [sys.executable, str(root / "docs/research/native-proof-strength/threshold_objective_cases.py")],
        check=True,
        env=child_env,
    )
