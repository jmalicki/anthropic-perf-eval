"""Check exact FLOW alternatives separately from the native OR-Tools runtime."""

import os
from pathlib import Path
import subprocess
import sys


def test_flow_all_different():
    root = Path(__file__).resolve().parents[1]
    paths = [str(root), str(root / "packages/cpsat_lab"), os.environ.get("PYTHONPATH", "")]
    subprocess.run(
        [sys.executable, str(root / "docs/research/native-flow-alldiff/check_flow.py")],
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))},
    )
