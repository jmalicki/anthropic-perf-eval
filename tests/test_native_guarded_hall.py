"""Exercise the finite guarded Hall fixture in isolation from the native extension."""

import os
from pathlib import Path
import subprocess
import sys


def test_guarded_hall_score():
    root = Path(__file__).resolve().parents[1]
    paths = [str(root), os.environ.get("PYTHONPATH", "")]
    subprocess.run(
        [sys.executable, str(root / "docs/research/native-resource-mix/check_guarded_hall.py")],
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))},
    )
