"""Run issue conservation checks in an isolated OR-Tools process."""

import os
from pathlib import Path
import subprocess
import sys


def test_native_issue_conservation():
    root = Path(__file__).resolve().parents[1]
    paths = [root / "docs/research/native-proof-strength", root / "packages/cpsat_lab", root]
    cases = Path(__file__).with_name("native_issue_conservation_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))},
        check=True,
    )
