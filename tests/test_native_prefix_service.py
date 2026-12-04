"""Check the conditional native prefix and drain inequality in an isolated process."""

import os
from pathlib import Path
import subprocess
import sys


def test_signed_prefix_service():
    root = Path(__file__).resolve().parents[1]
    paths = [str(root / "packages/cpsat_lab"), str(root), os.environ.get("PYTHONPATH", "")]
    subprocess.run(
        [sys.executable, str(root / "docs/research/native-proof-strength/check_prefix_service.py")],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))},
        check=True,
    )
